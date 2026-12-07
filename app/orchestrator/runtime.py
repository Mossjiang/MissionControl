from __future__ import annotations

import hashlib
import json
import os
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from langgraph.types import Command

from app.adapters.claude import ClaudeAdapter
from app.adapters.dsh import DshAdapter
from app.config.locator import ProjectLocator
from app.config.loader import ProjectRegistry
from app.evaluation.tracing import TracingSession, add_attrs
from app.evidence.screenshots import ScreenshotEvidence
from app.events.store import EventStore
from app.execution.attempt import AgentExecutor, AgentRunSpec, AttemptRunner, AttemptSpec
from app.execution.clone_workspace import CloneWorkspace
from app.execution.git_workspace import Worktree, WorkspaceError
from app.execution.manifest import ArtifactManifest
from app.execution.paths import wsl_to_win
from app.knowledge.store import KnowledgeStore
from app.orchestrator.graph import GraphDeps, State, build_graph
from app.orchestrator.nodes import make_ingest_node, make_jira_sync_node
from app.routing.resolver import SecurityViolation, load_policy, load_templates, resolve
from app.test_runner.planner import plan as plan_tests
from app.test_runner.runner import TestRunner

WINDOWS_GIT = "/mnt/e/software/Git/cmd/git.exe"
PROMPT_VERSION = "2026-12-07.1"


@dataclass(frozen=True)
class NodeCall:
    """Marker for a node callable; kept for type readability."""


def _git_head(repo: Path) -> str:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


class OrchestratorRuntime:
    def __init__(
        self,
        *,
        registry: ProjectRegistry,
        projects_path: Path,
        repo_paths: dict[str, Path],
        workspace_root: Path,
        jira,
        executor: AgentExecutor,
        checkpointer,
        templates_dir: Path,
        transition_name: str = "已解决",
        test_runner: TestRunner | None = None,
        event_store: EventStore | None = None,
        knowledge_store: KnowledgeStore | None = None,
        tracer: TracingSession | None = None,
        screenshot_evidence: ScreenshotEvidence | None = None,
    ) -> None:
        self.registry = registry
        self.projects_path = Path(projects_path)
        self.repo_paths = {key: Path(value) for key, value in repo_paths.items()}
        self.workspace_root = Path(workspace_root)
        self.jira = jira
        self.executor = executor
        self.templates = load_templates(templates_dir)
        self.policy = load_policy(templates_dir / "routing-policy.yaml")
        self.test_runner = test_runner or TestRunner()
        self.locator = ProjectLocator(registry, self.projects_path)
        self.event_store = event_store
        self.knowledge_store = knowledge_store
        self.tracer = tracer
        self.screenshot_evidence = screenshot_evidence
        self._ingest_node = make_ingest_node(self.locator)
        self._jira_node = make_jira_sync_node(self.jira, transition_name=transition_name)
        self.graph = build_graph(
            self._deps(),
            checkpointer,
        )

    def _emit(
        self,
        state: State,
        event_type: str,
        payload: dict[str, Any] | None = None,
        *,
        stage: str | None = None,
        attempt_id: str | None = None,
    ) -> None:
        if self.event_store is None:
            return
        self.event_store.append(
            state["run_id"],
            event_type,
            payload,
            stage=stage,
            attempt_id=attempt_id,
        )

    def _append(
        self,
        run_id: str,
        event_type: str,
        payload: dict[str, Any] | None = None,
        *,
        stage: str | None = None,
        attempt_id: str | None = None,
    ) -> None:
        if self.event_store is None:
            return
        self.event_store.append(
            run_id,
            event_type,
            payload,
            stage=stage,
            attempt_id=attempt_id,
        )

    def _record_interrupts(self, run_id: str, result: dict[str, Any]) -> None:
        for item in result.get("__interrupt__") or []:
            value = getattr(item, "value", item)
            value = value if isinstance(value, dict) else {}
            gate = value.get("gate")
            stage = value.get("stage") or ("plan" if gate == "plan" else None)
            self._append(
                run_id,
                "gate_opened",
                {
                    "gate": gate,
                    "stage": stage,
                    "reason": value.get("reason"),
                    "attempt_id": value.get("attempt_id"),
                    "options": value.get("options") or [],
                },
                stage=stage,
                attempt_id=value.get("attempt_id"),
            )

    def _deps(self) -> GraphDeps:
        return GraphDeps(
            ingest=self._ingest,
            route=self._route,
            plan=self._plan,
            dev=self._dev,
            test=self._test,
            jira_sync=self._jira_sync,
            retrospect=self._retrospect,
        )

    def _ingest(self, state: State) -> dict[str, Any]:
        result = self._ingest_node(state)
        ticket = state.get("ticket") or {}
        self._emit(
            state,
            "project_resolved",
            {
                "project_id": result.get("project_id"),
                "jira_project_key": result.get("jira_project_key"),
                "summary": ticket.get("summary"),
                "description": (ticket.get("description") or "")[:2000],
                "labels": ticket.get("labels") or [],
                "ticket_status": ticket.get("status"),
            },
        )
        return result

    def _project(self, state: State):
        return self.registry.get(state["project_id"])

    def _workspace(self, project_id: str) -> CloneWorkspace:
        repo = self.repo_paths[project_id]
        use_windows_git = str(repo).startswith("/mnt/") and Path(WINDOWS_GIT).exists()
        return CloneWorkspace(
            repo,
            self.workspace_root,
            git_executable=WINDOWS_GIT if use_windows_git else None,
            windows_paths=use_windows_git,
        )

    def _attempt_runner(self, project_id: str) -> AttemptRunner:
        return AttemptRunner(
            self._workspace(project_id),
            executor=self.executor,
            test_runner=self.test_runner,
            synthesize_manifest=True,
        )

    def _route(self, state: State) -> dict[str, Any]:
        project_id = state["project_id"]
        project = self._project(state)
        decision = resolve(state["ticket"], self.templates, self.policy)
        repo = self.repo_paths[project_id]
        self._emit(
            state,
            "routing_resolved",
            {
                "template": decision["template"],
                "sensitive": decision["sensitive"],
                "all_internal": decision["all_internal"],
                "external_entries": decision["external_entries"],
            },
        )
        return {
            "routing": decision,
            "last_accepted_commit": _git_head(repo),
            "status": "routed",
        }

    def _ticket_text(self, state: State) -> str:
        ticket = state["ticket"]
        fields = ticket.get("fields") or {}
        summary = ticket.get("summary") or fields.get("summary") or ""
        description = ticket.get("description") or fields.get("description") or ""
        return f"{summary}\n\n{description}".strip()

    def _prompt(self, state: State, stage: str, artifact_dir: Path, *, windows: bool) -> str:
        artifact = wsl_to_win(str(artifact_dir)) if windows else str(artifact_dir)
        separator = "\\" if windows else "/"
        hint = state["ticket"].get("plan_hint") or ""
        knowledge = state.get("knowledge") or []
        knowledge_text = "\n".join(
            f"- {entry.get('content', '')}" for entry in knowledge[:5]
        )
        header = (
            "You are the {stage} stage of an automated Jira delivery pipeline.\n"
            "Work only inside the current workspace. Follow the repository conventions.\n"
            "Ticket: {key}\n{context}\n"
            "{hint}\n"
            "{knowledge}\n"
        ).format(
            stage=stage,
            key=state["ticket"].get("key", ""),
            context=self._ticket_text(state),
            hint=(f"Focus hint: {hint}" if hint else ""),
            knowledge=(
                f"Project knowledge to consider:\n{knowledge_text}"
                if knowledge_text
                else ""
            ),
        )
        if stage == "plan":
            return (
                header
                + "Inspect the repository and produce a concrete implementation plan.\n"
                + f"Write the plan to {artifact}{separator}plan.md.\n"
                + "If you can, also write a manifest.json with "
                + '{"stage":"plan","result_commit":null,"artifacts":{"plan.md":"plan.md"}}.\n'
                + "Do not modify product code in this stage."
            )
        plan = (state.get("plan") or {}).get("content") or "(no plan content)"
        return (
            header
            + "Implement the approved plan in the current workspace. Commit your changes.\n\n"
            + "Plan:\n"
            + plan
            + "\n\nRules:\n"
            + "- Do not leave uncommitted changes.\n"
            + f"- Write a short diff summary to {artifact}{separator}diff_summary.md.\n"
            + "- Write manifest.json with the result commit: "
            + '{"stage":"dev","result_commit":"<git rev-parse HEAD>","artifacts":{"diff_summary.md":"diff_summary.md"}}.\n'
            + "- Do not push, merge, or modify files outside this workspace."
        )

    def _agent_spec(
        self, state: State, stage: str, artifact_dir: Path
    ) -> tuple[AgentRunSpec, str]:
        decision = state["routing"]
        entry = decision["stages"][stage]
        agent = entry.get("agent")
        if agent == "claude-code":
            if decision.get("sensitive") and not os.environ.get(
                "INTERNAL_ANTHROPIC_BASE_URL"
            ):
                raise SecurityViolation(
                    "security run requires INTERNAL_ANTHROPIC_BASE_URL; "
                    "refusing to use the default Claude endpoint"
                )
            adapter = ClaudeAdapter(settings={}, mcp_servers={})
            prompt = self._prompt(state, stage, artifact_dir, windows=False)
            invocation = adapter.build_invocation(
                decision,
                stage,
                artifact_dir,
                prompt=prompt,
                allowed_tools=["Read", "Grep", "Glob", "Bash", "Edit", "Write"],
                permission_mode="acceptEdits",
                max_budget_usd=2.0,
            )
            return (
                AgentRunSpec(
                    command=invocation.command,
                    env=invocation.env,
                    runtime="wsl",
                ),
                prompt,
            )
        if agent == "dsh":
            adapter = DshAdapter()
            prompt = self._prompt(state, stage, artifact_dir, windows=True)
            invocation = adapter.build_invocation(
                decision,
                stage,
                artifact_dir,
                prompt=prompt,
            )
            command = list(invocation.command)
            artifact_windows = wsl_to_win(str(artifact_dir))
            if artifact_windows.startswith(("C:", "D:", "E:")):
                command[-1:-1] = ["--add-dir", artifact_windows]
            return (
                AgentRunSpec(
                    command=command,
                    stdin=invocation.stdin,
                    env_from_dsh=invocation.env_from_dsh,
                    runtime="windows-dsh",
                ),
                prompt,
            )
        raise ValueError(f"unsupported agent for {stage}: {agent!r}")

    def _record_prompt(
        self,
        state: State,
        stage: str,
        attempt_id: str,
        artifact_dir: Path,
        prompt: str,
    ) -> dict[str, Any]:
        prompt_path = artifact_dir / "prompt.md"
        prompt_path.write_text(prompt, encoding="utf-8")
        try:
            prompt_path.chmod(0o600)
        except OSError:
            pass
        decision = state["routing"]
        entry = (decision.get("stages") or {}).get(stage, {})
        metadata = {
            "stage": stage,
            "attempt_id": attempt_id,
            "prompt_ref": f"artifacts/{attempt_id}/prompt.md",
            "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
            "prompt_chars": len(prompt),
            "prompt_version": PROMPT_VERSION,
            "template": decision.get("template"),
            "model": entry.get("model"),
            "knowledge_refs": len(state.get("knowledge") or []),
        }
        (artifact_dir / "prompt.json").write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return metadata

    def _run_attempt(
        self,
        state: State,
        stage: str,
        base_commit: str,
        required: list[str],
    ) -> dict[str, Any]:
        attempt_id = f"{stage}-{uuid.uuid4().hex[:8]}"
        artifact_dir = Path(state["run_dir"]) / "artifacts" / attempt_id
        artifact_dir.mkdir(parents=True, exist_ok=True)
        agent_spec, prompt = self._agent_spec(state, stage, artifact_dir)
        prompt_meta = self._record_prompt(
            state, stage, attempt_id, artifact_dir, prompt
        )
        self._emit(
            state,
            "attempt_started",
            {"stage": stage, "attempt_id": attempt_id, "base_commit": base_commit},
            stage=stage,
            attempt_id=attempt_id,
        )
        runner = self._attempt_runner(state["project_id"])
        spec = AttemptSpec(
            run_id=state["run_id"],
            attempt_id=attempt_id,
            stage=stage,
            base_commit=base_commit,
            agent=agent_spec,
            artifact_dir=artifact_dir,
            required_artifacts=required,
        )
        decision = state["routing"]
        entry = (decision.get("stages") or {}).get(stage, {})
        if self.tracer is None:
            result = runner.run(spec)
        else:
            with self.tracer.span(
                "attempt",
                run_id=state["run_id"],
                stage=stage,
                attempt_id=attempt_id,
                template=decision.get("template"),
                model=entry.get("model"),
                internal=entry.get("internal", True),
                external=entry.get("internal") is False,
                knowledge_refs=len(state.get("knowledge") or []),
                prompt_sha256=prompt_meta["prompt_sha256"],
                prompt_chars=prompt_meta["prompt_chars"],
                prompt_version=prompt_meta["prompt_version"],
            ) as current:
                result = runner.run(spec)
                add_attrs(
                    current,
                    accepted=result.accepted,
                    result_commit=result.result_commit,
                    cost_usd=0.0,
                )
        payload: dict[str, Any] = {
            "attempt_id": attempt_id,
            "accepted": result.accepted,
            "reason": result.reason,
            "base_commit": result.base_commit,
            "result_commit": result.result_commit,
            "artifact_dir": str(artifact_dir),
            "worktree": result.worktree_path,
            "knowledge_refs": len(state.get("knowledge") or []),
            "prompt_ref": prompt_meta["prompt_ref"],
            "prompt_sha256": prompt_meta["prompt_sha256"],
            "prompt_chars": prompt_meta["prompt_chars"],
            "prompt_version": prompt_meta["prompt_version"],
        }
        if stage == "plan":
            plan_path = artifact_dir / "plan.md"
            if plan_path.exists():
                payload["content"] = plan_path.read_text(encoding="utf-8")
        if stage == "dev":
            summary_path = artifact_dir / "diff_summary.md"
            if summary_path.exists():
                payload["summary"] = summary_path.read_text(encoding="utf-8")
        self._emit(
            state,
            "attempt_finished",
            {
                "stage": stage,
                "attempt_id": attempt_id,
                "accepted": result.accepted,
                "reason": result.reason,
                "result_commit": result.result_commit,
                "plan_content": payload.get("content"),
                "diff_summary": payload.get("summary"),
                "knowledge_refs": payload["knowledge_refs"],
                "prompt_ref": payload["prompt_ref"],
                "prompt_sha256": payload["prompt_sha256"],
                "prompt_chars": payload["prompt_chars"],
                "prompt_version": payload["prompt_version"],
            },
            stage=stage,
            attempt_id=attempt_id,
        )
        if not result.accepted:
            payload["pending_retry"] = {
                "stage": stage,
                "attempt_id": attempt_id,
                "reason": result.reason,
            }
        return payload

    def _plan(self, state: State) -> dict[str, Any]:
        knowledge: list[dict[str, Any]] = []
        if self.knowledge_store is not None:
            knowledge = [
                entry.to_dict()
                for entry in self.knowledge_store.retrieve_for_plan(
                    state["project_id"], self._ticket_text(state)
                )
            ]
            self._emit(
                state,
                "knowledge_retrieved",
                {
                    "count": len(knowledge),
                    "entries": [
                        {"id": entry["id"], "content": entry["content"][:200]}
                        for entry in knowledge
                    ],
                },
            )
        state = {**state, "knowledge": knowledge}
        override = state.get("plan_override")
        if override and Path(override).exists():
            attempt_id = f"plan-reuse-{uuid.uuid4().hex[:8]}"
            artifact_dir = Path(state["run_dir"]) / "artifacts" / attempt_id
            artifact_dir.mkdir(parents=True, exist_ok=True)
            content = Path(override).read_text(encoding="utf-8")
            (artifact_dir / "plan.md").write_text(content, encoding="utf-8")
            ArtifactManifest(
                run_id=state["run_id"],
                attempt_id=attempt_id,
                stage="plan",
                base_commit=state["last_accepted_commit"],
                artifacts={"plan.md": "plan.md"},
            ).write(artifact_dir / "manifest.json")
            self._emit(
                state,
                "attempt_finished",
                {
                    "stage": "plan",
                    "attempt_id": attempt_id,
                    "accepted": True,
                    "reason": "reused existing plan.md",
                },
                stage="plan",
                attempt_id=attempt_id,
            )
            return {
                "plan": {
                    "attempt_id": attempt_id,
                    "accepted": True,
                    "reason": "reused existing plan.md",
                    "base_commit": state["last_accepted_commit"],
                    "result_commit": state["last_accepted_commit"],
                    "artifact_dir": str(artifact_dir),
                    "content": content,
                },
                "knowledge": knowledge,
            }
        payload = self._run_attempt(
            state,
            "plan",
            state["last_accepted_commit"],
            ["plan.md"],
        )
        update: dict[str, Any] = {"plan": payload, "knowledge": knowledge}
        if not payload["accepted"]:
            update["pending_retry"] = {
                "stage": "plan",
                "attempt_id": payload["attempt_id"],
                "reason": payload["reason"],
            }
        return update

    def _dev(self, state: State) -> dict[str, Any]:
        override = state.get("dev_override")
        if override and Path(override).is_dir():
            path = Path(override)
            attempt_id = path.name
            artifact_dir = Path(state["run_dir"]) / "artifacts" / attempt_id
            artifact_dir.mkdir(parents=True, exist_ok=True)
            worktree = Worktree(
                attempt_id=attempt_id,
                path=path,
                branch="main",
                base_commit=state["last_accepted_commit"],
            )
            workspace = self._workspace(state["project_id"])
            try:
                commit = workspace.accept(worktree)
            except WorkspaceError as exc:
                reason = str(exc)
                return {
                    "dev": {
                        "attempt_id": attempt_id,
                        "accepted": False,
                        "reason": reason,
                        "base_commit": worktree.base_commit,
                        "result_commit": workspace.head(worktree),
                        "artifact_dir": str(artifact_dir),
                        "worktree": str(path),
                    },
                    "pending_retry": {
                        "stage": "dev",
                        "attempt_id": attempt_id,
                        "reason": reason,
                    },
                }
            diff = workspace.diff(worktree)
            summary = "# Diff summary\n\n```diff\n" + diff[:8000] + "\n```\n"
            (artifact_dir / "diff_summary.md").write_text(summary, encoding="utf-8")
            ArtifactManifest(
                run_id=state["run_id"],
                attempt_id=attempt_id,
                stage="dev",
                base_commit=worktree.base_commit,
                result_commit=commit,
                artifacts={"diff_summary.md": "diff_summary.md"},
            ).write(artifact_dir / "manifest.json")
            self._emit(
                state,
                "attempt_finished",
                {
                    "stage": "dev",
                    "attempt_id": attempt_id,
                    "accepted": True,
                    "reason": "reused existing dev workspace",
                    "result_commit": commit,
                },
                stage="dev",
                attempt_id=attempt_id,
            )
            return {
                "dev": {
                    "attempt_id": attempt_id,
                    "accepted": True,
                    "reason": "reused existing dev workspace",
                    "base_commit": worktree.base_commit,
                    "result_commit": commit,
                    "artifact_dir": str(artifact_dir),
                    "worktree": str(path),
                    "summary": summary,
                },
                "last_accepted_commit": commit,
                "pending_retry": {},
            }
        payload = self._run_attempt(
            state,
            "dev",
            state["last_accepted_commit"],
            ["diff_summary.md"],
        )
        update: dict[str, Any] = {"dev": payload}
        if payload["accepted"]:
            update["last_accepted_commit"] = payload["result_commit"]
            update["pending_retry"] = {}
        else:
            update["pending_retry"] = {
                "stage": "dev",
                "attempt_id": payload["attempt_id"],
                "reason": payload["reason"],
            }
        return update

    def _changed_files(self, project_id: str, base: str, result: str) -> list[str]:
        return self._workspace(project_id).changed_files(base, result)

    async def _test(self, state: State) -> dict[str, Any]:
        project = self._project(state)
        dev = state["dev"]
        attempt_id = f"test-{uuid.uuid4().hex[:8]}"
        artifact_dir = Path(state["run_dir"]) / "artifacts" / attempt_id
        worktree = self._workspace(state["project_id"]).prepare(
            attempt_id, dev["result_commit"]
        )
        changed_files = self._changed_files(
            state["project_id"], dev["base_commit"], dev["result_commit"]
        )
        test_plan = plan_tests(project, changed_files or [])
        decision = state.get("routing") or {}
        if self.tracer is None:
            report = self.test_runner.run(
                test_plan,
                workspace_root=worktree.path,
                toolchain=project.toolchain,
                artifacts_dir=artifact_dir,
            )
        else:
            with self.tracer.span(
                "attempt",
                run_id=state["run_id"],
                stage="test",
                attempt_id=attempt_id,
                template=decision.get("template"),
                internal=True,
                external=False,
            ) as current:
                report = self.test_runner.run(
                    test_plan,
                    workspace_root=worktree.path,
                    toolchain=project.toolchain,
                    artifacts_dir=artifact_dir,
                )
                add_attrs(current, accepted=report.passed, cost_usd=0.0)
        report_path = artifact_dir / "test_report.md"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(report.to_markdown(), encoding="utf-8")
        screenshots: list[dict[str, Any]] = []
        if report.passed and self.screenshot_evidence is not None:
            pages = [
                page
                for component in project.components.values()
                if component.screenshots and component.screenshots.enabled
                for page in component.screenshots.pages
            ]
            if pages:
                try:
                    manifest = await self.screenshot_evidence.capture_and_attach(
                        state["ticket"]["key"],
                        pages,
                        artifact_dir,
                        caption=f"{state['ticket']['key']} test evidence",
                    )
                    screenshots = list(manifest.get("records") or [])
                except Exception as exc:
                    self._emit(
                        state,
                        "screenshot_failed",
                        {"reason": str(exc), "pages": pages},
                        stage="test",
                    )
        if screenshots:
            self._emit(
                state,
                "screenshots_captured",
                {"count": len(screenshots), "records": screenshots},
                stage="test",
                attempt_id=attempt_id,
            )
        self._emit(
            state,
            "test_finished",
            {
                "attempt_id": attempt_id,
                "accepted": report.passed,
                "reason": report.reason,
                "report": report.to_markdown(),
                "screenshots": screenshots,
            },
            stage="test",
            attempt_id=attempt_id,
        )
        payload: dict[str, Any] = {
            "attempt_id": attempt_id,
            "accepted": report.passed,
            "reason": report.reason,
            "report": report.to_markdown(),
            "worktree": str(worktree.path),
            "screenshots": screenshots,
        }
        update: dict[str, Any] = {"test": payload}
        if not report.passed:
            update["pending_retry"] = {
                "stage": "test",
                "attempt_id": attempt_id,
                "reason": report.reason,
            }
        return update

    async def _jira_sync(self, state: State) -> dict[str, Any]:
        if self.tracer is None:
            result = await self._jira_node(state)
        else:
            with self.tracer.span(
                "jira_sync", run_id=state["run_id"], ticket=state["ticket"].get("key")
            ) as current:
                result = await self._jira_node(state)
                add_attrs(
                    current,
                    status=result.get("status"),
                    errors=len((result.get("jira") or {}).get("errors", [])),
                )
        screenshots = (state.get("test") or {}).get("screenshots") or []
        attachment_ids = [
            record.get("attachment_id")
            for record in screenshots
            if record.get("attachment_id")
        ]
        self._emit(
            state,
            "jira_sync",
            {
                "status": result.get("status"),
                "comment_id": (result.get("jira") or {}).get("comment_id"),
                "transition": (result.get("jira") or {}).get("transition"),
                "errors": (result.get("jira") or {}).get("errors", []),
                "attachments": attachment_ids,
                "screenshots": [record.get("path") for record in screenshots],
            },
        )
        return result

    def _retrospect(self, state: State) -> dict[str, Any]:
        proposals: list[dict[str, Any]] = []
        if self.knowledge_store is not None:
            ticket_key = state["ticket"].get("key", "")
            dev = state.get("dev") or {}
            test = state.get("test") or {}
            template = (state.get("routing") or {}).get("template")
            files = [
                line[3:].strip()
                for line in str(dev.get("summary") or "").splitlines()
                if line.startswith("+++") or line.startswith("---")
            ]
            content = (
                f"{ticket_key} 交付经验：模板 {template}；"
                f"结果提交 {str(dev.get('result_commit') or '-')[:8]}；"
                f"测试{'通过' if test.get('accepted') else '未通过'}"
                f"（{test.get('reason') or '无说明'}）。"
                f"改动范围：{', '.join(sorted(set(files))[:8]) or '见 diff'}。"
            )
            entry = self.knowledge_store.add(
                project_id=state["project_id"],
                content=content,
                run_id=state["run_id"],
                ticket_key=ticket_key,
                entry_type="retrospect",
                confidence=0.5,
                provenance={
                    "run_id": state["run_id"],
                    "template": template,
                    "result_commit": dev.get("result_commit"),
                    "test_report": (state.get("test") or {}).get("report"),
                },
            )
            proposals = [entry.to_dict()]
        self._emit(
            state,
            "retrospect",
            {
                "knowledge_count": len(proposals),
                "proposals": proposals,
            },
        )
        return {"knowledge_proposals": proposals, "status": "retrospect_done"}

    async def invoke(
        self,
        ticket: dict[str, Any],
        *,
        run_id: str,
        run_dir: str | Path,
        plan_override: str | Path | None = None,
    ) -> dict[str, Any]:
        config = {"configurable": {"thread_id": run_id}}
        initial: dict[str, Any] = {
            "run_id": run_id,
            "ticket": ticket,
            "run_dir": str(run_dir),
        }
        if plan_override is not None:
            initial["plan_override"] = str(plan_override)
        if self.tracer is None:
            result = await self.graph.ainvoke(initial, config)
        else:
            with self.tracer.span(
                "run.command", run_id=run_id, ticket=ticket.get("key")
            ) as current:
                result = await self.graph.ainvoke(initial, config)
                decision = result.get("routing") or {}
                external = decision.get("external_entries") or []
                add_attrs(
                    current,
                    template=decision.get("template"),
                    internal=not external,
                    external=bool(external),
                    status=result.get("status"),
                )
        self._record_interrupts(run_id, result)
        return result

    async def resume(self, run_id: str, value: Any) -> dict[str, Any]:
        config = {"configurable": {"thread_id": run_id}}
        snapshot = await self.graph.aget_state(config)
        values = getattr(snapshot, "values", None) or {}
        stage = (values.get("pending_retry") or {}).get("stage") or "plan"
        action = value.get("action") if isinstance(value, dict) else None
        approved = bool(value.get("approved")) if isinstance(value, dict) else bool(value)
        resolved_action = action or ("approve" if approved else "reject")
        self._append(
            run_id,
            "gate_resolved",
            {"action": resolved_action, "approved": approved},
            stage=stage,
        )
        if self.tracer is None:
            result = await self.graph.ainvoke(Command(resume=value), config)
        else:
            with self.tracer.span(
                "human_gate",
                run_id=run_id,
                stage=stage,
                action=resolved_action,
                approved=approved,
                internal=True,
                external=False,
            ):
                result = await self.graph.ainvoke(Command(resume=value), config)
        self._record_interrupts(run_id, result)
        return result

    async def continue_run(self, run_id: str) -> dict[str, Any]:
        config = {"configurable": {"thread_id": run_id}}
        return await self.graph.ainvoke(None, config)

    async def continue_with_dev_override(
        self, run_id: str, workspace_path: str | Path
    ) -> dict[str, Any]:
        config = {"configurable": {"thread_id": run_id}}
        await self.graph.aupdate_state(
            config, {"dev_override": str(workspace_path)}
        )
        return await self.graph.ainvoke(None, config)
