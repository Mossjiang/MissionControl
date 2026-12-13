from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import threading
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from langgraph.types import Command

from app.adapters.claude import ClaudeAdapter
from app.adapters.dsh import DshAdapter
from app.config.locator import ProjectLocator
from app.config.loader import ProjectRegistry
from app.evaluation.tracing import TracingSession, add_attrs
from app.evidence.screenshots import ScreenshotEvidence
from app.events.models import Event
from app.events.store import EventStore
from app.execution.attempt import AgentExecutor, AgentRunSpec, AttemptRunner, AttemptSpec
from app.execution.clone_workspace import CloneWorkspace
from app.execution.code_search import CodeSearcher
from app.execution.git_workspace import Worktree, WorkspaceError
from app.execution.manifest import ArtifactManifest
from app.execution.paths import wsl_to_win
from app.execution.processes import read_process_identity
from app.knowledge.store import KnowledgeStore
from app.orchestrator.dev_brief import render_dev_brief
from app.orchestrator.graph import GraphDeps, State, build_graph
from app.orchestrator.nodes import make_ingest_node, make_jira_sync_node
from app.routing.resolver import (
    STAGES,
    SecurityViolation,
    apply_stage_overrides,
    load_agent_profiles,
    load_policy,
    load_templates,
    resolve,
)
from app.test_runner.planner import plan as plan_tests
from app.test_runner.runner import TestRunner

WINDOWS_GIT = "/mnt/e/software/Git/cmd/git.exe"
PROMPT_VERSION = "2026-12-13.2"

# Hard tool policy for dev. Prompt text alone did not stop repository-wide
# discovery or compiler probing in the pilot.  Claude Code permission deny
# rules are enforced before a tool call runs; keep them in sync with the dev
# prompt contract.
DEV_TOOL_DENY = (
    "Bash(find /:*)",
    "Bash(grep -rn:*)",
    "Bash(grep -r:*)",
    "Bash(grep -R:*)",
    "Bash(dotnet csc:*)",
    "Bash(dotnet:*)",
    "Bash(msbuild:*)",
    "Bash(mono:*)",
    "Bash(mcs:*)",
    "Bash(csc:*)",
    "Read(./**/*.min.js)",
    "Read(./**/*.min.css)",
    "Read(./**/vendor/**)",
    "Read(./**/packages/**)",
    "Read(./**/bin/**)",
    "Read(./**/obj/**)",
    "Read(./**/*.designer.cs)",
    "Read(./**/*.Designer.cs)",
)

DEFAULT_STAGE_EFFORT = {"plan": "medium", "dev": "medium"}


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


def _test_failure_summary(report, failed_checks: list[dict[str, Any]]) -> str:
    """Build a bounded test-failure summary for the retry gate and dev prompt."""
    lines = [f"Test failure: {report.reason}"]
    for check in failed_checks[:10]:
        label = ":".join(
            str(check.get(key) or "")
            for key in ("component", "phase", "name")
        )
        detail = check.get("detail") or check.get("failure_class") or "failed"
        lines.append(f"- {label}: {detail}")
    try:
        report_text = report.to_markdown()
    except Exception:
        report_text = ""
    excerpt = report_text[:1500].strip()
    if excerpt:
        lines += ["", "Test report excerpt:", excerpt]
    return "\n".join(lines)[:4000]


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
        stop_event: threading.Event | None = None,
        code_search: CodeSearcher | None = None,
    ) -> None:
        self.registry = registry
        self.projects_path = Path(projects_path)
        self.repo_paths = {key: Path(value) for key, value in repo_paths.items()}
        self.workspace_root = Path(workspace_root)
        self.jira = jira
        self.executor = executor
        self.templates = load_templates(templates_dir)
        self.agent_profiles = load_agent_profiles(Path(templates_dir) / "agents.yaml")
        self.policy = load_policy(templates_dir / "routing-policy.yaml")
        self.test_runner = test_runner or TestRunner()
        self.locator = ProjectLocator(registry, self.projects_path)
        self.event_store = event_store
        self.knowledge_store = knowledge_store
        self.tracer = tracer
        self.screenshot_evidence = screenshot_evidence
        self.stop_event = stop_event or threading.Event()
        self.stop_reason = "user_stopped"
        self.code_search = code_search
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
    ) -> Event | None:
        if self.event_store is None:
            return None
        return self.event_store.append(
            run_id,
            event_type,
            payload,
            stage=stage,
            attempt_id=attempt_id,
        )

    def request_stop(self, reason: str = "user_stopped") -> None:
        """Ask the next safe checkpoint to terminate the current attempt."""

        if not self.stop_event.is_set():
            self.stop_reason = reason
        self.stop_event.set()

    @property
    def stop_requested(self) -> bool:
        return self.stop_event.is_set()

    def _stopped_update(
        self,
        state: State,
        stage: str,
        *,
        attempt_id: str | None = None,
        payload: dict[str, Any] | None = None,
        reason: str | None = None,
        agent_terminated: bool = True,
    ) -> dict[str, Any]:
        details = dict(payload or {})
        self._emit(
            state,
            "run_stopped",
            {
                "reason": reason or self.stop_reason,
                "stage": stage,
                "attempt_id": attempt_id,
                "worktree": details.get("worktree"),
                "failed_patch_ref": details.get("failed_patch_ref"),
                "agent_terminated": agent_terminated,
            },
            stage=stage,
            attempt_id=attempt_id,
        )
        return {
            "stopped": True,
            "status": "blocked",
            "pending_retry": {},
            "pending_limit": {},
            "retry_decision": {},
            "limit_decision": {},
        }

    def _record_interrupts(self, run_id: str, result: dict[str, Any]) -> None:
        for item in result.get("__interrupt__") or []:
            value = getattr(item, "value", item)
            value = value if isinstance(value, dict) else {}
            gate = value.get("gate")
            stage = value.get("stage") or ("plan" if gate == "plan" else None)
            gate_event = self._append(
                run_id,
                "gate_opened",
                {
                    "gate": gate,
                    "stage": stage,
                    "reason": value.get("reason"),
                    "attempt_id": value.get("attempt_id"),
                    "diff_summary": value.get("diff_summary"),
                    "failure_summary": value.get("failure_summary"),
                    "failed_checks": value.get("failed_checks") or [],
                    "report_ref": value.get("report_ref"),
                    "retry_modes": value.get("retry_modes") or [],
                    "default_mode": value.get("default_mode"),
                    "options": value.get("options") or [],
                    "limit_kind": value.get("limit_kind"),
                    "turns": value.get("turns"),
                    "tool_calls": value.get("tool_calls"),
                    "cost_usd": value.get("cost_usd"),
                    "cumulative_cost_usd": value.get("cumulative_cost_usd"),
                    "session_id": value.get("session_id"),
                    "resumable": value.get("resumable"),
                    "can_continue": value.get("can_continue"),
                    "can_restart": value.get("can_restart"),
                    "next_limits": value.get("next_limits") or {},
                    "summary_ref": value.get("summary_ref"),
                    "summary_preview": value.get("summary_preview"),
                },
                stage=stage,
                attempt_id=value.get("attempt_id"),
            )
            if gate_event is None:
                continue
            plan = value.get("plan")
            plan_attempt_id = (
                plan.get("attempt_id") if isinstance(plan, dict) else None
            )
            if gate == "plan":
                review_message = "计划已就绪，批准后进入 dev。"
            elif gate == "limit":
                kind = value.get("limit_kind") or "limit"
                review_message = (
                    f"阶段 {stage or '当前阶段'} 达到 {kind} 限额；"
                    "等待人工决定继续、总结后重启或终止。"
                )
            elif gate == "retry":
                review_message = (
                    f"阶段 {stage or '当前阶段'} 失败，等待人工决定重试或终止。"
                )
            elif value.get("type") == "project_unresolved":
                review_message = str(
                    value.get("question") or "项目未映射，等待人工选择。"
                )
            else:
                review_message = "等待人工审核。"
            self._append(
                run_id,
                "review_request",
                {
                    "message": review_message,
                    "review_type": value.get("type") or "gate",
                    "gate": gate,
                    "stage": stage,
                    "attempt_id": value.get("attempt_id"),
                    "plan_attempt_id": plan_attempt_id,
                    "question": value.get("question"),
                    "reason": value.get("reason"),
                    "options": value.get("options") or [],
                    "retry_modes": value.get("retry_modes") or [],
                    "default_mode": value.get("default_mode"),
                    "diff_summary": value.get("diff_summary"),
                    "failure_summary": value.get("failure_summary"),
                    "failed_checks": value.get("failed_checks") or [],
                    "report_ref": value.get("report_ref"),
                    "jira_key": value.get("jira_key"),
                    "issue_key": value.get("issue_key"),
                    "candidates": value.get("candidates") or [],
                    "limit_kind": value.get("limit_kind"),
                    "turns": value.get("turns"),
                    "tool_calls": value.get("tool_calls"),
                    "cost_usd": value.get("cost_usd"),
                    "cumulative_cost_usd": value.get("cumulative_cost_usd"),
                    "session_id": value.get("session_id"),
                    "resumable": value.get("resumable"),
                    "can_continue": value.get("can_continue"),
                    "can_restart": value.get("can_restart"),
                    "next_limits": value.get("next_limits") or {},
                    "summary_ref": value.get("summary_ref"),
                    "summary_preview": value.get("summary_preview"),
                    "gate_seq": gate_event.seq,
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
        decision = resolve(
            state["ticket"],
            self.templates,
            self.policy,
            override=state.get("template_override"),
        )
        decision = apply_stage_overrides(
            decision,
            state.get("stage_overrides"),
            self.agent_profiles,
        )
        repo = self.repo_paths[project_id]
        self._emit(
            state,
            "routing_resolved",
            {
                "template": decision["template"],
                "sensitive": decision["sensitive"],
                "all_internal": decision["all_internal"],
                "external_entries": decision["external_entries"],
                "template_override": decision.get("override"),
                "stage_overrides": decision.get("stage_overrides") or {},
                "stages": {
                    stage: {
                        key: entry.get(key)
                        for key in (
                            "agent",
                            "provider",
                            "model",
                            "internal",
                            "profile",
                            "base_url_env",
                            "auth_token_env",
                        )
                    }
                    for stage, entry in decision["stages"].items()
                },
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

    def _code_search_block(self, state: State, project) -> str:
        if self.code_search is None:
            return ""
        ticket = state.get("ticket") or {}
        ticket_text = self._ticket_text(state)[:2000]
        summary = str(ticket.get("summary") or "")[:500]
        queries = [ticket_text]
        for template in project.code_search.queries:
            try:
                query = template.format(ticket=ticket_text, summary=summary)
            except (KeyError, ValueError):
                query = template
            if query.strip():
                queries.append(query)
        queries = list(dict.fromkeys(query for query in queries if query.strip()))[:4]
        repo_path = self.repo_paths.get(state["project_id"]) or Path(
            project.repo_path
        )
        try:
            outcome = self.code_search.search(
                repo_path,
                queries,
                project.code_search,
                project_id=state["project_id"],
            )
        except Exception as exc:
            self._emit(
                state,
                "code_search",
                {
                    "status": "error",
                    "reason": str(exc)[:300],
                    "query_count": len(queries),
                    "result_count": 0,
                    "files": [],
                    "chars": 0,
                    "duration_ms": 0,
                },
                stage="plan",
            )
            return ""
        self._emit(state, "code_search", outcome.summary(), stage="plan")
        return outcome.prompt_block(project.code_search.max_chars)

    def _prompt(
        self,
        state: State,
        stage: str,
        artifact_dir: Path,
        *,
        windows: bool,
        continued_from_patch: bool = False,
        rework_from_test: bool = False,
    ) -> str:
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
            plan_entry = (
                (state.get("routing") or {}).get("stages") or {}
            ).get("plan", {})
            plan_cap = plan_entry.get("max_tool_calls")
            if (
                isinstance(plan_cap, int)
                and not isinstance(plan_cap, bool)
                and plan_cap > 0
            ):
                exploration = (
                    f"Keep exploration bounded: use at most {plan_cap} tool calls. "
                    "As soon as you can name the files to change and the approach, "
                    "stop searching and write the plan; plan.md is the required "
                    "artifact. If you reach the limit, write plan.md with the "
                    "evidence you already have.\n"
                )
            else:
                exploration = (
                    "Keep exploration bounded: as soon as you can name the files "
                    "to change and the approach, stop searching and write the plan; "
                    "plan.md is the required artifact. Do not keep exploring after "
                    "the files and approach are clear.\n"
                )
            code_block = ""
            if self.code_search is not None and state.get("project_id"):
                code_block = self._code_search_block(
                    state, self._project(state)
                )
            if code_block:
                code_block = code_block + "\n\n"
            return (
                header
                + "Inspect the repository and produce a concrete implementation plan.\n"
                + "The workspace is an already-prepared clean snapshot. Do not run "
                + "git status or scan the whole repository; use targeted Read/Grep/Glob "
                + "calls in the likely component directories.\n"
                + exploration
                + code_block
                + "Structure plan.md with these sections:\n"
                + "## Objective and scope\n"
                + "## Files to change\n"
                + "## Required changes\n"
                + "## Constraints\n"
                + "## Build and acceptance\n"
                + "Put every build command, test command, and acceptance case under "
                + "'Build and acceptance'; the dev stage never sees that section.\n"
                + f"Write the plan to {artifact}{separator}plan.md.\n"
                + "If you can, also write a manifest.json with "
                + '{"stage":"plan","result_commit":null,"artifacts":{"plan.md":"plan.md"}}.\n'
                + "Do not modify product code in this stage."
            )
        plan = (state.get("plan") or {}).get("content") or ""
        brief = render_dev_brief(plan)
        brief_text = brief.text or "(the approved plan has no implementation sections)"
        dev_entry = ((state.get("routing") or {}).get("stages") or {}).get("dev", {})
        max_tool_calls = dev_entry.get("max_tool_calls")
        budget_line = (
            f"- Hard limit: at most {max_tool_calls} tool calls. The harness "
            "stops the attempt when the limit is reached, so do not spend calls "
            "on broad discovery.\n"
            if (
                isinstance(max_tool_calls, int)
                and not isinstance(max_tool_calls, bool)
                and max_tool_calls > 0
            )
            else ""
        )
        checkpoint_line = (
            "- Hard checkpoint: immediately after your last edit, run "
            '`git add -A && git commit --no-verify -m "<summary>"` and write '
            "manifest.json. Do not inspect, build, or verify anything before "
            "that commit and manifest exist. If you approach the tool-call "
            "limit, commit what you have and write the manifest instead of "
            "continuing to explore.\n"
            if dev_entry.get("checkpoint_after_edits", True)
            else ""
        )
        retry_note = ""
        if continued_from_patch:
            previous = ((state.get("pending_retry") or {}).get("reason") or "")[:500]
            retry_note = (
                "\n\nRetry context: the diff from the previous failed attempt is "
                "already applied in this workspace. Do not rediscover the "
                "repository or recreate those edits. Review the applied changes, "
                "finish what is missing, then commit and write manifest.json."
            )
            if previous:
                retry_note += f"\nPrevious failure: {previous}"
        rework_note = ""
        if rework_from_test:
            test = state.get("test") or {}
            reason = (test.get("reason") or "")[:500]
            failed = test.get("failed_checks") or []
            check_lines: list[str] = []
            for check in failed[:10]:
                label = ":".join(
                    str(check.get(key) or "")
                    for key in ("component", "phase", "name")
                )
                detail = (
                    check.get("detail")
                    or check.get("failure_class")
                    or "failed"
                )
                check_lines.append(f"- {label}: {detail}")
            rework_note = (
                "\n\nRetry context: the test stage failed on the current dev "
                "commit. Fix only the product-code problem reported below, then "
                "commit and write manifest.json. Do not re-run the tests; the "
                "test stage owns verification."
            )
            if reason:
                rework_note += f"\nTest failure: {reason}"
            if check_lines:
                rework_note += "\nFailed checks:\n" + "\n".join(check_lines)
            report_text = (test.get("report") or "")[:1500].strip()
            if report_text:
                rework_note += "\nTest report excerpt:\n" + report_text
        return (
            header
            + "Implement only the approved file changes in the current workspace.\n\n"
            + "Dev brief (implementation sections from the approved plan):\n"
            + brief_text
            + retry_note
            + rework_note
            + "\n\nDev contract:\n"
            + "- Edit only the product files and changes required by the dev brief.\n"
            + "- Do not build or test. The test stage owns build and verification.\n"
            + "- Do not run repository-wide searches (`find /`, recursive grep "
            "from the repository root) or compiler discovery (`dotnet csc`, "
            "`mono`, `mcs`).\n"
            + "- Do not read minified JS, vendor or package directories, bin/obj "
            "output, or designer-generated files.\n"
            + "- The dev brief's 'Files to change' list is authoritative; do not "
            "rediscover the repository or re-read unrelated files.\n"
            + budget_line
            + checkpoint_line
            + "- Dev is complete only after:\n"
            + "  1. all required files are edited;\n"
            + "  2. git commit succeeds;\n"
            + "  3. manifest.json is written with result_commit.\n"
            + "  Then stop.\n\n"
            + "Rules:\n"
            + "- Do not leave uncommitted changes.\n"
            + f"- Write a short diff summary to {artifact}{separator}diff_summary.md.\n"
            + "- Write manifest.json with the result commit: "
            + '{"stage":"dev","result_commit":"<git rev-parse HEAD>","artifacts":{"diff_summary.md":"diff_summary.md"}}.\n'
            + "- Do not push, merge, or modify files outside this workspace."
        )

    def _claude_settings(self, stage: str) -> dict[str, Any]:
        """Return Claude Code settings enforced before tool execution."""
        if stage == "dev":
            return {"permissions": {"deny": list(DEV_TOOL_DENY)}}
        return {}

    def _claude_git_env(self, artifact_dir: Path, repo_path: Path) -> dict[str, str]:
        """Route Claude's internal read-only git probes to Windows Git.

        Claude Code runs ``git status`` during startup. WSL Git on ``/mnt/*``
        can take minutes on these Windows worktrees, blocking the whole plan
        before the model is called. Windows Git against the same checkout
        completes in milliseconds, and the plan stage has no Bash tool, so
        this shim only affects Claude's own probes.
        """
        if not str(repo_path).startswith("/mnt/") or not Path(WINDOWS_GIT).exists():
            return {}
        shim_dir = artifact_dir / ".bin"
        shim_dir.mkdir(parents=True, exist_ok=True)
        shim = shim_dir / "git"
        shim.write_text(
            "#!/usr/bin/env bash\n"
            "args=()\n"
            'for arg in "$@"; do\n'
            '  case "$arg" in\n'
            "    /mnt/?/*)\n"
            '      drive="${arg:5:1}"; rest="${arg:7}"\n'
            '      args+=("${drive^^}:/${rest}")\n'
            "      ;;\n"
            "    *)\n"
            '      args+=("$arg")\n'
            "      ;;\n"
            "  esac\n"
            "done\n"
            f'exec "{WINDOWS_GIT}" "${{args[@]}}"\n',
            encoding="utf-8",
        )
        shim.chmod(0o755)
        existing = os.environ.get("PATH", "")
        return {"PATH": f"{shim_dir}:{existing}" if existing else str(shim_dir)}

    def _agent_spec(
        self,
        state: State,
        stage: str,
        artifact_dir: Path,
        *,
        continued_from_patch: bool = False,
        rework_from_test: bool = False,
        prompt_override: str | None = None,
        resume_session_id: str | None = None,
        extra_dirs: list[Path] | None = None,
    ) -> tuple[AgentRunSpec, str]:
        decision = state["routing"]
        entry = decision["stages"][stage]
        agent = entry.get("agent")
        max_tool_calls = entry.get("max_tool_calls")
        if max_tool_calls == 0:
            max_tool_calls = None
        max_turns = entry.get("max_turns")
        if max_turns == 0:
            max_turns = None
        if agent == "claude-code":
            if decision.get("sensitive"):
                base_env = entry.get("base_url_env") or "INTERNAL_ANTHROPIC_BASE_URL"
                if not os.environ.get(str(base_env)):
                    raise SecurityViolation(
                        f"security run requires {base_env}; "
                        "refusing to use the default Claude endpoint"
                    )
            adapter = ClaudeAdapter(
                settings=self._claude_settings(stage), mcp_servers={}
            )
            prompt = prompt_override or self._prompt(
                state,
                stage,
                artifact_dir,
                windows=False,
                continued_from_patch=continued_from_patch,
                rework_from_test=rework_from_test,
            )
            allowed_tools = (
                ["Read", "Grep", "Glob", "Write"]
                if stage == "plan"
                else ["Read", "Grep", "Glob", "Bash", "Edit", "Write"]
            )
            max_budget = entry.get("max_budget_usd")
            if max_budget == 0:
                max_budget = None
            elif not isinstance(max_budget, (int, float)) or isinstance(
                max_budget, bool
            ):
                max_budget = 5.0 if stage == "plan" else 8.0
            effort = entry.get("effort") or DEFAULT_STAGE_EFFORT.get(stage)
            invocation = adapter.build_invocation(
                decision,
                stage,
                artifact_dir,
                prompt=prompt,
                allowed_tools=allowed_tools,
                tools=(
                    "Read,Grep,Glob,Write,Skill" if stage == "plan" else None
                ),
                permission_mode="acceptEdits",
                effort=effort,
                max_budget_usd=max_budget,
                resume_session_id=resume_session_id,
                extra_dirs=extra_dirs,
            )
            env = dict(invocation.env)
            shim_env = self._claude_git_env(
                artifact_dir, self.repo_paths[state["project_id"]]
            )
            env.update(shim_env)
            return (
                AgentRunSpec(
                    command=invocation.command,
                    env=env,
                    runtime="wsl",
                    max_turns=max_turns,
                    max_tool_calls=max_tool_calls,
                    windows_git_shim=bool(shim_env),
                    resume_session_id=resume_session_id,
                ),
                prompt,
            )
        if agent == "dsh":
            adapter = DshAdapter()
            prompt = prompt_override or self._prompt(
                state,
                stage,
                artifact_dir,
                windows=True,
                continued_from_patch=continued_from_patch,
                rework_from_test=rework_from_test,
            )
            invocation = adapter.build_invocation(
                decision,
                stage,
                artifact_dir,
                prompt=prompt,
                session_id=resume_session_id,
            )
            command = list(invocation.command)
            artifact_windows = wsl_to_win(str(artifact_dir))
            if artifact_windows.startswith(("C:", "D:", "E:")):
                command[-1:-1] = ["--add-dir", artifact_windows]
            for extra_dir in extra_dirs or []:
                extra_windows = wsl_to_win(str(extra_dir))
                if extra_windows.startswith(("C:", "D:", "E:")):
                    command[-1:-1] = ["--add-dir", extra_windows]
            return (
                AgentRunSpec(
                    command=command,
                    stdin=invocation.stdin,
                    env_from_dsh=invocation.env_from_dsh,
                    runtime="windows-dsh",
                    max_turns=max_turns,
                    max_tool_calls=max_tool_calls,
                ),
                prompt,
            )
        raise ValueError(f"unsupported agent for {stage}: {agent!r}")

    @staticmethod
    def _effective_limits(stage: str, entry: dict[str, Any]) -> dict[str, Any]:
        tool_calls = entry.get("max_tool_calls")
        if not isinstance(tool_calls, int) or isinstance(tool_calls, bool):
            tool_calls = None
        elif tool_calls == 0:
            tool_calls = None
        turns = entry.get("max_turns")
        if not isinstance(turns, int) or isinstance(turns, bool):
            turns = None
        elif turns == 0:
            turns = None
        budget = entry.get("max_budget_usd")
        if not isinstance(budget, (int, float)) or isinstance(budget, bool):
            budget = 5.0 if stage == "plan" else 8.0
        return {
            "max_tool_calls": tool_calls,
            "max_turns": turns,
            "max_budget_usd": budget,
        }

    def _next_limits(
        self, stage: str, entry: dict[str, Any], limit_kind: str
    ) -> dict[str, Any]:
        limits = self._effective_limits(stage, entry)
        if limit_kind == "max_tool_calls":
            current = limits["max_tool_calls"]
            limits["max_tool_calls"] = (
                current * 2
                if isinstance(current, int) and current > 0
                else current
            )
        elif limit_kind == "max_turns":
            current = limits["max_turns"]
            limits["max_turns"] = (
                current * 2
                if isinstance(current, int) and current > 0
                else current
            )
        elif limit_kind == "budget":
            # Claude applies --max-budget-usd per invocation, including on
            # resume.  Reuse the same allowance for the continuation.
            pass
        return limits

    @staticmethod
    def _with_stage_limits(
        state: State, stage: str, limits: dict[str, Any]
    ) -> State:
        routing = dict(state.get("routing") or {})
        stages = dict(routing.get("stages") or {})
        entry = dict(stages.get(stage) or {})
        entry.update(limits)
        stages[stage] = entry
        routing["stages"] = stages
        return {**state, "routing": routing}

    def _resume_context(
        self, state: State, stage: str, artifact_dir: Path
    ) -> dict[str, Any] | None:
        decision = state.get("limit_decision") or {}
        pending = state.get("pending_limit") or {}
        action = decision.get("action") if isinstance(decision, dict) else None
        if action not in ("continue", "restart-summary"):
            return None
        if pending.get("stage") != stage:
            return None
        if action == "continue" and not pending.get("resumable"):
            raise ValueError(
                "cannot continue: the previous agent session or workspace "
                "is not resumable"
            )
        worktree = pending.get("worktree")
        if not worktree or not Path(worktree).exists():
            raise ValueError(
                f"limit continuation workspace does not exist: {worktree}"
            )
        summary = ""
        summary_ref = pending.get("summary_ref")
        if summary_ref:
            summary_path = Path(state["run_dir"]) / str(summary_ref)
            if summary_path.exists():
                summary = summary_path.read_text(encoding="utf-8")[:12_000]
        return {
            "mode": action,
            "pending": pending,
            "worktree": str(worktree),
            "worktree_branch": pending.get("worktree_branch"),
            "session_id": pending.get("session_id"),
            "prior_cumulative_cost_usd": pending.get("cumulative_cost_usd"),
            "next_limits": pending.get("next_limits") or {},
            "summary": summary,
            "artifact_dir": artifact_dir,
        }

    def _continuation_prompt(
        self,
        state: State,
        stage: str,
        artifact_dir: Path,
        *,
        windows: bool,
    ) -> str:
        pending = state.get("pending_limit") or {}
        limit_kind = pending.get("limit_kind") or "limit"
        artifact = wsl_to_win(str(artifact_dir)) if windows else str(artifact_dir)
        separator = "\\" if windows else "/"
        ticket = state["ticket"].get("key", "")
        if stage == "plan":
            task = (
                f"Write the complete plan to {artifact}{separator}plan.md now, "
                "then write manifest.json. Use the findings already in this "
                "session; do not repeat completed exploration."
            )
        elif stage == "dev":
            task = (
                "The workspace still contains the edits from this session. "
                "Finish only the missing work, then commit with git and write "
                "manifest.json. Do not build or run tests; the test stage owns "
                "verification."
            )
        else:
            task = "Continue the current stage and finish its required artifacts."
        return (
            f"You are continuing the same {stage} agent session for {ticket}. "
            f"The previous attempt stopped at the {limit_kind} limit.\n"
            "Do not restart or rediscover work that is already complete. "
            f"{task}\n"
            "If another limit is reached, stop and wait for the human decision "
            "instead of starting over."
        )

    def _restart_prompt(
        self,
        state: State,
        stage: str,
        artifact_dir: Path,
        *,
        windows: bool,
        summary: str,
    ) -> str:
        base = self._prompt(state, stage, artifact_dir, windows=windows)
        if not summary.strip():
            return base
        return (
            base
            + "\n\nPrior attempt summary (reuse this context; do not repeat "
            "completed exploration):\n"
            + summary[:12_000]
        )

    def _limit_pending(
        self,
        state: State,
        stage: str,
        payload: dict[str, Any],
        result,
    ) -> dict[str, Any]:
        entry = (state.get("routing") or {}).get("stages", {}).get(stage, {})
        next_limits = self._next_limits(stage, entry, str(result.limit_kind))
        summary_ref = result.limit_summary_ref
        summary_preview = ""
        if summary_ref:
            summary_path = Path(state["run_dir"]) / summary_ref
            if summary_path.exists():
                summary_preview = summary_path.read_text(encoding="utf-8")[:3000]
        worktree = payload.get("worktree")
        can_restart = bool(worktree and Path(worktree).exists())
        return {
            "stage": stage,
            "attempt_id": result.attempt_id,
            "limit_kind": result.limit_kind,
            "reason": result.reason,
            "turns": result.turns,
            "tool_calls": result.tool_calls,
            "cost_usd": result.cost_usd,
            "cumulative_cost_usd": result.cumulative_cost_usd,
            "session_id": result.session_id,
            "resumable": bool(result.resumable and can_restart),
            "can_continue": bool(result.resumable and can_restart),
            "can_restart": can_restart,
            "worktree": worktree,
            "worktree_branch": result.worktree_branch,
            "artifact_dir": payload.get("artifact_dir"),
            "base_commit": result.base_commit,
            "failed_patch_ref": payload.get("failed_patch_ref"),
            "next_limits": next_limits,
            "summary_ref": summary_ref,
            "summary_preview": summary_preview,
        }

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
        *,
        initial_patch: str | None = None,
        rework_from_test: bool = False,
    ) -> dict[str, Any]:
        attempt_id = f"{stage}-{uuid.uuid4().hex[:8]}"
        artifact_dir = Path(state["run_dir"]) / "artifacts" / attempt_id
        artifact_dir.mkdir(parents=True, exist_ok=True)
        resume_ctx = self._resume_context(state, stage, artifact_dir)
        prompt_override: str | None = None
        resume_session_id: str | None = None
        resume_worktree: str | None = None
        resume_worktree_branch: str | None = None
        prior_cumulative: float | None = None
        cost_is_session_cumulative = False
        extra_dirs: list[Path] = []
        if resume_ctx is not None:
            state = self._with_stage_limits(
                state, stage, resume_ctx["next_limits"]
            )
            entry = state["routing"]["stages"][stage]
            windows = entry.get("agent") == "dsh"
            if resume_ctx["mode"] == "continue":
                resume_session_id = resume_ctx["session_id"]
                prompt_override = self._continuation_prompt(
                    state, stage, artifact_dir, windows=windows
                )
            else:
                prompt_override = self._restart_prompt(
                    state,
                    stage,
                    artifact_dir,
                    windows=windows,
                    summary=resume_ctx["summary"],
                )
            resume_worktree = resume_ctx["worktree"]
            resume_worktree_branch = resume_ctx["worktree_branch"]
            prior_cumulative = resume_ctx["prior_cumulative_cost_usd"]
            cost_is_session_cumulative = bool(
                resume_ctx["mode"] == "continue"
                and entry.get("agent") == "claude-code"
            )
            old_artifact = (resume_ctx["pending"] or {}).get("artifact_dir")
            if old_artifact and Path(old_artifact).exists():
                extra_dirs.append(Path(old_artifact))
        agent_spec, prompt = self._agent_spec(
            state,
            stage,
            artifact_dir,
            continued_from_patch=initial_patch is not None,
            rework_from_test=rework_from_test,
            prompt_override=prompt_override,
            resume_session_id=resume_session_id,
            extra_dirs=extra_dirs,
        )

        def _on_started(pid: int) -> None:
            identity = read_process_identity(pid)
            self._emit(
                state,
                "agent_started",
                {
                    "stage": stage,
                    "attempt_id": attempt_id,
                    "pid": pid,
                    "pgid": identity.pgid if identity else None,
                    "start_ticks": identity.start_ticks if identity else None,
                },
                stage=stage,
                attempt_id=attempt_id,
            )

        agent_spec = replace(agent_spec, on_started=_on_started)
        prompt_meta = self._record_prompt(
            state, stage, attempt_id, artifact_dir, prompt
        )
        self._emit(
            state,
            "attempt_started",
            {
                "stage": stage,
                "attempt_id": attempt_id,
                "base_commit": base_commit,
                "windows_git_shim": agent_spec.windows_git_shim,
                "resumed_from": (
                    resume_ctx["pending"].get("attempt_id")
                    if resume_ctx
                    else None
                ),
                "resume_mode": resume_ctx["mode"] if resume_ctx else None,
                "session_id": resume_session_id,
            },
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
            initial_patch=initial_patch,
            resume_worktree=resume_worktree,
            resume_worktree_branch=resume_worktree_branch,
            prior_cumulative_cost_usd=prior_cumulative,
            cost_is_session_cumulative=cost_is_session_cumulative,
            cancel_event=self.stop_event,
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
                    cost_usd=(
                        result.cost_usd if result.cost_usd is not None else 0.0
                    ),
                    turns=result.turns,
                    tool_calls=result.tool_calls,
                    input_tokens=result.input_tokens,
                    cache_read_input_tokens=result.cache_read_input_tokens,
                    output_tokens=result.output_tokens,
                    agent_duration_ms=result.duration_ms,
                    failure_class=result.failure_class,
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
            "turns": result.turns,
            "tool_calls": result.tool_calls,
            "cost_usd": result.cost_usd,
            "cumulative_cost_usd": result.cumulative_cost_usd,
            "input_tokens": result.input_tokens,
            "cache_read_input_tokens": result.cache_read_input_tokens,
            "output_tokens": result.output_tokens,
            "duration_ms": result.duration_ms,
            "terminal_reason": result.terminal_reason,
            "failure_class": result.failure_class,
            "cancelled": result.cancelled,
            "limit_kind": result.limit_kind,
            "session_id": result.session_id,
            "resumable": result.resumable,
            "limit_summary_ref": result.limit_summary_ref,
            "worktree_branch": result.worktree_branch,
            "resume_mode": resume_ctx["mode"] if resume_ctx else None,
            "resumed_from": (
                resume_ctx["pending"].get("attempt_id") if resume_ctx else None
            ),
            "windows_git_shim": agent_spec.windows_git_shim,
        }
        if result.failure_artifacts:
            payload["failure_artifacts"] = list(result.failure_artifacts)
            payload["failed_patch_ref"] = (
                f"artifacts/{attempt_id}/failed.patch"
            )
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
                "turns": result.turns,
                "tool_calls": result.tool_calls,
                "cost_usd": result.cost_usd,
                "cumulative_cost_usd": result.cumulative_cost_usd,
                "input_tokens": result.input_tokens,
                "cache_read_input_tokens": result.cache_read_input_tokens,
                "output_tokens": result.output_tokens,
                "duration_ms": result.duration_ms,
                "terminal_reason": result.terminal_reason,
                "failure_class": result.failure_class,
                "cancelled": result.cancelled,
                "limit_kind": result.limit_kind,
                "session_id": result.session_id,
                "resumable": result.resumable,
                "limit_summary_ref": result.limit_summary_ref,
                "worktree_branch": result.worktree_branch,
                "resume_mode": payload.get("resume_mode"),
                "resumed_from": payload.get("resumed_from"),
                "windows_git_shim": agent_spec.windows_git_shim,
                "failed_patch_ref": payload.get("failed_patch_ref"),
            },
            stage=stage,
            attempt_id=attempt_id,
        )
        if result.failure_class == "dev_tool_budget_exceeded":
            self._emit(
                state,
                "dev_tool_budget_exceeded",
                {
                    "attempt_id": attempt_id,
                    "cap_hit": result.cap_hit,
                    "tool_calls": result.tool_calls,
                    "turns": result.turns,
                    "cost_usd": result.cost_usd,
                    "input_tokens": result.input_tokens,
                    "cache_read_input_tokens": result.cache_read_input_tokens,
                    "output_tokens": result.output_tokens,
                    "failed_patch_ref": payload.get("failed_patch_ref"),
                },
                stage=stage,
                attempt_id=attempt_id,
            )
        elif result.failure_class == "dev_budget_exhausted":
            self._emit(
                state,
                "dev_budget_exhausted",
                {
                    "attempt_id": attempt_id,
                    "terminal_reason": result.terminal_reason,
                    "cost_usd": result.cost_usd,
                    "tool_calls": result.tool_calls,
                    "turns": result.turns,
                    "input_tokens": result.input_tokens,
                    "cache_read_input_tokens": result.cache_read_input_tokens,
                    "output_tokens": result.output_tokens,
                    "failed_patch_ref": payload.get("failed_patch_ref"),
                },
                stage=stage,
                attempt_id=attempt_id,
            )
        if result.limit_kind:
            limit_pending = self._limit_pending(
                state, stage, payload, result
            )
            payload["limit"] = limit_pending
            self._emit(
                state,
                "limit_reached",
                {
                    "stage": stage,
                    "attempt_id": attempt_id,
                    "limit_kind": result.limit_kind,
                    "reason": result.reason,
                    "turns": result.turns,
                    "tool_calls": result.tool_calls,
                    "cost_usd": result.cost_usd,
                    "cumulative_cost_usd": result.cumulative_cost_usd,
                    "session_id": result.session_id,
                    "resumable": result.resumable,
                    "next_limits": limit_pending["next_limits"],
                    "summary_ref": result.limit_summary_ref,
                },
                stage=stage,
                attempt_id=attempt_id,
            )
        elif not result.accepted:
            payload["pending_retry"] = {
                "stage": stage,
                "attempt_id": attempt_id,
                "reason": result.reason,
            }
        return payload

    def _plan(self, state: State) -> dict[str, Any]:
        if self.stop_requested:
            return self._stopped_update(
                state, "plan", agent_terminated=False
            )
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
        limit_active = bool(
            state.get("limit_decision") and state.get("pending_limit")
        )
        override = state.get("plan_override")
        if override and Path(override).exists() and not limit_active:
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
                "retry_decision": {},
                "pending_limit": {},
                "limit_decision": {},
            }
        payload = self._run_attempt(
            state,
            "plan",
            state["last_accepted_commit"],
            ["plan.md"],
        )
        if payload.get("cancelled"):
            update = self._stopped_update(
                state,
                "plan",
                attempt_id=payload.get("attempt_id"),
                payload=payload,
            )
            update["plan"] = payload
            update["knowledge"] = knowledge
            return update
        update: dict[str, Any] = {
            "plan": payload,
            "knowledge": knowledge,
            "retry_decision": {},
            "limit_decision": {},
        }
        if payload.get("limit"):
            update["pending_limit"] = payload["limit"]
            update["pending_retry"] = {}
        elif not payload["accepted"]:
            update["pending_limit"] = {}
            update["pending_retry"] = {
                "stage": "plan",
                "attempt_id": payload["attempt_id"],
                "reason": payload["reason"],
            }
        else:
            update["pending_limit"] = {}
        return update

    def _dev(self, state: State) -> dict[str, Any]:
        if self.stop_requested:
            return self._stopped_update(state, "dev", agent_terminated=False)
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
                    "retry_decision": {},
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
                "pending_limit": {},
                "retry_decision": {},
                "limit_decision": {},
            }

        limit_active = bool(
            state.get("limit_decision") and state.get("pending_limit")
        )
        pending = {} if limit_active else (state.get("pending_retry") or {})
        rework_from_test = pending.get("stage") == "test"
        initial_patch: str | None = None
        if not rework_from_test and not limit_active:
            retry = state.get("retry_decision") or {}
            retry_mode = retry.get("mode") if isinstance(retry, dict) else None
            if retry_mode is None:
                retry_mode = pending.get("default_mode") or "restart-clean"
            if retry_mode not in ("continue-from-patch", "restart-clean"):
                raise ValueError(f"unknown retry mode: {retry_mode}")
            if retry_mode == "continue-from-patch":
                patch_ref = pending.get("failed_patch_ref")
                patch_path = (
                    Path(state["run_dir"]) / patch_ref if patch_ref else None
                )
                if patch_path is None or not patch_path.exists():
                    reason = (
                        "patch_apply_failed: failed.patch is missing for the "
                        "continue-from-patch retry"
                    )
                    return {
                        "dev": {
                            "attempt_id": pending.get("attempt_id"),
                            "accepted": False,
                            "reason": reason,
                            "base_commit": state["last_accepted_commit"],
                            "result_commit": state["last_accepted_commit"],
                            "artifact_dir": None,
                            "worktree": None,
                        },
                        "pending_retry": {
                            "stage": "dev",
                            "attempt_id": pending.get("attempt_id"),
                            "reason": reason,
                            "retry_modes": ["restart-clean"],
                            "default_mode": "restart-clean",
                        },
                        "retry_decision": {},
                    }
                initial_patch = patch_path.read_text(encoding="utf-8")

        payload = self._run_attempt(
            state,
            "dev",
            state["last_accepted_commit"],
            ["diff_summary.md"],
            initial_patch=initial_patch,
            rework_from_test=rework_from_test,
        )
        if payload.get("cancelled"):
            update = self._stopped_update(
                state,
                "dev",
                attempt_id=payload.get("attempt_id"),
                payload=payload,
            )
            update["dev"] = payload
            return update
        update: dict[str, Any] = {
            "dev": payload,
            "retry_decision": {},
            "limit_decision": {},
        }
        if payload.get("limit"):
            update["pending_limit"] = payload["limit"]
            update["pending_retry"] = {}
        elif payload["accepted"]:
            update["last_accepted_commit"] = payload["result_commit"]
            update["pending_retry"] = {}
            update["pending_limit"] = {}
        else:
            update["pending_limit"] = {}
            pending_retry: dict[str, Any] = {
                "stage": "dev",
                "attempt_id": payload["attempt_id"],
                "reason": payload["reason"],
            }
            patch_ref = payload.get("failed_patch_ref")
            patch_path = (
                Path(payload["artifact_dir"]) / "failed.patch"
                if patch_ref
                else None
            )
            has_patch = bool(
                patch_path
                and patch_path.exists()
                and patch_path.stat().st_size > 0
            )
            if has_patch:
                failure_class = payload.get("failure_class")
                if failure_class == "patch_apply_failed":
                    # Re-applying the same invalid patch cannot succeed.
                    retry_modes = ["restart-clean"]
                    default_mode = "restart-clean"
                else:
                    retry_modes = ["continue-from-patch", "restart-clean"]
                    default_mode = (
                        "continue-from-patch"
                        if failure_class
                        in ("dev_tool_budget_exceeded", "dev_budget_exhausted")
                        else "restart-clean"
                    )
                pending_retry.update(
                    {
                        "failed_patch_ref": patch_ref,
                        "retry_modes": retry_modes,
                        "default_mode": default_mode,
                    }
                )
                diff_path = (
                    Path(payload["artifact_dir"]) / "failed_diff.md"
                )
                if diff_path.exists():
                    pending_retry["diff_summary"] = diff_path.read_text(
                        encoding="utf-8"
                    )[:4000]
            update["pending_retry"] = pending_retry
        return update

    def _changed_files(self, project_id: str, base: str, result: str) -> list[str]:
        return self._workspace(project_id).changed_files(base, result)

    async def _test(self, state: State) -> dict[str, Any]:
        if self.stop_requested:
            return self._stopped_update(state, "test", agent_terminated=False)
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

        def _run_checks():
            return self.test_runner.run(
                test_plan,
                workspace_root=worktree.path,
                toolchain=project.toolchain,
                artifacts_dir=artifact_dir,
                cancel_event=self.stop_event,
            )

        if self.tracer is None:
            report = await asyncio.to_thread(_run_checks)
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
                report = await asyncio.to_thread(_run_checks)
                add_attrs(current, accepted=report.passed, cost_usd=0.0)
        cancelled = self.stop_requested
        report_path = artifact_dir / "test_report.md"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(report.to_markdown(), encoding="utf-8")
        screenshots: list[dict[str, Any]] = []
        if report.passed and not cancelled and self.screenshot_evidence is not None:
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
        failed_checks = [
            {
                "component": check.component,
                "phase": check.phase,
                "name": check.name,
                "detail": check.detail,
                "failure_class": check.failure_class,
                "log_path": check.log_path,
            }
            for check in report.checks
            if check.status == "failed"
        ]
        failure_class = next(
            (
                check["failure_class"]
                for check in failed_checks
                if check["failure_class"]
            ),
            None,
        )
        report_ref = f"artifacts/{attempt_id}/test_report.md"
        accepted = report.passed and not cancelled
        reason = "run stopped by user" if cancelled else report.reason
        failure_summary = (
            None
            if accepted or cancelled
            else _test_failure_summary(report, failed_checks)
        )
        self._emit(
            state,
            "test_finished",
            {
                "attempt_id": attempt_id,
                "accepted": accepted,
                "cancelled": cancelled,
                "reason": reason,
                "report": report.to_markdown(),
                "screenshots": screenshots,
                "failed_checks": failed_checks,
                "failure_class": failure_class,
                "report_ref": report_ref,
                "failure_summary": failure_summary,
                "retry_modes": (
                    [] if accepted or cancelled else ["fix-in-dev", "retry"]
                ),
                "default_mode": None if accepted or cancelled else "fix-in-dev",
            },
            stage="test",
            attempt_id=attempt_id,
        )
        payload: dict[str, Any] = {
            "attempt_id": attempt_id,
            "accepted": accepted,
            "cancelled": cancelled,
            "reason": reason,
            "report": report.to_markdown(),
            "report_ref": report_ref,
            "worktree": str(worktree.path),
            "screenshots": screenshots,
            "failed_checks": failed_checks,
            "failure_class": failure_class,
        }
        if cancelled:
            update = self._stopped_update(
                state,
                "test",
                attempt_id=attempt_id,
                payload=payload,
            )
            update["test"] = payload
            return update
        update: dict[str, Any] = {"test": payload}
        if not accepted:
            update["pending_retry"] = {
                "stage": "test",
                "attempt_id": attempt_id,
                "reason": reason,
                "report_ref": report_ref,
                "failed_checks": failed_checks,
                "failure_class": failure_class,
                "failure_summary": failure_summary,
                # Re-running the same checks rarely fixes a code failure; send
                # the failure evidence back to dev by default.  "retry" is
                # still available for environment/flaky failures.
                "retry_modes": ["fix-in-dev", "retry"],
                "default_mode": "fix-in-dev",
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
        template_override: str | None = None,
        stage_overrides: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        config = {"configurable": {"thread_id": run_id}}
        initial: dict[str, Any] = {
            "run_id": run_id,
            "ticket": ticket,
            "run_dir": str(Path(run_dir).expanduser().resolve()),
        }
        if plan_override is not None:
            initial["plan_override"] = str(plan_override)
        if template_override is not None:
            initial["template_override"] = template_override
        if stage_overrides is not None:
            initial["stage_overrides"] = stage_overrides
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
        stage = (
            (values.get("pending_limit") or {}).get("stage")
            or (values.get("pending_retry") or {}).get("stage")
            or "plan"
        )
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
