from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Awaitable, Callable

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from app.api.context import InvalidAction
from app.config.loader import ProjectRegistry, ProjectNotFound
from app.config.locator import jira_project_key
from app.evaluation.tracing import TracingSession
from app.events.store import EventStore
from app.evidence.screenshots import PlaywrightCapturer, ScreenshotEvidence
from app.execution.attempt import AgentExecutor, SubprocessAgentExecutor
from app.knowledge.store import KnowledgeStore
from app.orchestrator.runtime import OrchestratorRuntime

JiraFactory = Callable[[], Awaitable[object]]


class JiraRunController:
    """Owns active runtimes and exposes start/approve/retry/abort actions."""

    def __init__(
        self,
        *,
        registry: ProjectRegistry,
        projects_path: Path,
        runs_root: Path,
        event_store: EventStore,
        jira_factory: JiraFactory,
        templates_dir: Path,
        transition_name: str = "解决问题",
        executor: AgentExecutor | None = None,
    ) -> None:
        self.registry = registry
        self.projects_path = Path(projects_path)
        self.runs_root = Path(runs_root).expanduser().resolve()
        self.event_store = event_store
        self.jira_factory = jira_factory
        self.templates_dir = Path(templates_dir)
        self.transition_name = transition_name
        self.executor = executor or SubprocessAgentExecutor()
        self.knowledge_store = KnowledgeStore(self.runs_root / "knowledge.sqlite")
        self._runtimes: dict[str, tuple[OrchestratorRuntime, object]] = {}
        self._tracers: dict[str, TracingSession] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._results: dict[str, dict] = {}

    def _unique_run_id(self, ticket_key: str) -> str:
        candidate = ticket_key
        suffix = 1
        while self.event_store.list_events(candidate, limit=1):
            suffix += 1
            candidate = f"{ticket_key}-{suffix}"
        return candidate

    def _ticket_payload(self, issue: dict) -> dict:
        fields = issue.get("fields") or {}
        return {
            "key": issue.get("key"),
            "summary": issue.get("summary") or fields.get("summary"),
            "description": issue.get("description") or fields.get("description"),
            "labels": issue.get("labels") or fields.get("labels") or [],
            "project": issue.get("project") or fields.get("project"),
            "status": issue.get("status") or fields.get("status"),
            "issue_type": issue.get("issue_type") or fields.get("issuetype"),
        }

    def _append(
        self,
        run_id: str,
        event_type: str,
        payload: dict | None = None,
        *,
        stage: str | None = None,
        attempt_id: str | None = None,
    ) -> None:
        self.event_store.append(
            run_id,
            event_type,
            payload,
            stage=stage,
            attempt_id=attempt_id,
        )

    async def start(self, ticket_key: str) -> dict:
        ticket_key = ticket_key.strip()
        if not ticket_key:
            raise InvalidAction("ticket key is required")
        run_id = self._unique_run_id(ticket_key)
        run_dir = self.runs_root / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        self._append(
            run_id,
            "session_created",
            {"ticket_key": ticket_key, "status": "starting"},
        )
        task = asyncio.create_task(
            self._start_session(run_id, ticket_key, run_dir)
        )
        self._tasks[run_id] = task
        task.add_done_callback(
            lambda finished: self._tasks.pop(run_id, None)
            if self._tasks.get(run_id) is finished
            else None
        )
        return {"run_id": run_id, "status": "starting", "interrupt": []}

    async def _start_session(
        self, run_id: str, ticket_key: str, run_dir: Path
    ) -> None:
        tracer: TracingSession | None = None
        saver_cm = None
        registered = False
        try:
            jira = await self.jira_factory()
            issue = await jira.get_issue(ticket_key)
            if not issue or not issue.get("key"):
                raise InvalidAction(f"Jira issue not found: {ticket_key}")
            ticket = self._ticket_payload(issue)
            try:
                project_id = next(
                    project_id
                    for project_id, project in self.registry.projects.items()
                    if jira_project_key(ticket_key) in project.jira_projects
                )
            except StopIteration as exc:
                raise InvalidAction(
                    f"Jira project {jira_project_key(ticket_key)} is not mapped "
                    f"in {self.projects_path}"
                ) from exc
            project = self.registry.get(project_id)
            repo_path = (
                Path(project.bootstrap.baseline_repo)
                if project.bootstrap and project.bootstrap.baseline_repo
                else Path(project.repo_path)
            )
            if not repo_path.exists():
                raise InvalidAction(f"baseline repo does not exist: {repo_path}")

            saver_cm = AsyncSqliteSaver.from_conn_string(
                str(run_dir / "checkpoint.sqlite")
            )
            saver = await saver_cm.__aenter__()
            tracer = TracingSession(run_dir / "spans.jsonl")
            runtime = OrchestratorRuntime(
                registry=self.registry,
                projects_path=self.projects_path,
                repo_paths={project_id: repo_path},
                workspace_root=project.workspace_root,
                jira=jira,
                executor=self.executor,
                checkpointer=saver,
                templates_dir=self.templates_dir,
                transition_name=self.transition_name,
                event_store=self.event_store,
                knowledge_store=self.knowledge_store,
                tracer=tracer,
                screenshot_evidence=ScreenshotEvidence(
                    PlaywrightCapturer(), jira
                ),
            )
            self._runtimes[run_id] = (runtime, saver_cm)
            self._tracers[run_id] = tracer
            registered = True
            result = await runtime.invoke(ticket, run_id=run_id, run_dir=run_dir)
            self._results[run_id] = result
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if registered:
                self._runtimes.pop(run_id, None)
                self._tracers.pop(run_id, None)
            if tracer is not None:
                tracer.shutdown()
            if saver_cm is not None:
                await saver_cm.__aexit__(None, None, None)
            self._append(
                run_id,
                "session_failed",
                {"reason": str(exc)[:2000]},
            )

    def _runtime(self, run_id: str) -> OrchestratorRuntime:
        entry = self._runtimes.get(run_id)
        if entry is None:
            raise InvalidAction(
                "run is not active in this process; restart the run from the board"
            )
        return entry[0]

    async def _schedule_resume(
        self, run_id: str, value: dict, action: str
    ) -> None:
        runtime = self._runtime(run_id)
        current = self._tasks.get(run_id)
        if current is not None and not current.done():
            raise InvalidAction("run is still processing; wait for the next gate")

        async def run_action() -> None:
            try:
                await runtime.resume(run_id, value)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._append(
                    run_id,
                    "action_failed",
                    {"action": action, "reason": str(exc)[:2000]},
                )

        task = asyncio.create_task(run_action())
        self._tasks[run_id] = task
        task.add_done_callback(
            lambda finished: self._tasks.pop(run_id, None)
            if self._tasks.get(run_id) is finished
            else None
        )

    async def approve(self, run_id: str, decision: dict | None = None) -> None:
        await self._schedule_resume(
            run_id, decision or {"approved": True}, "approve"
        )

    async def reject(self, run_id: str) -> None:
        await self._schedule_resume(run_id, {"approved": False}, "reject")

    async def retry(self, run_id: str, decision: dict | None = None) -> None:
        value = {"action": "retry", **(decision or {})}
        await self._schedule_resume(run_id, value, "retry")

    async def abort(self, run_id: str) -> None:
        await self._schedule_resume(run_id, {"action": "abort"}, "abort")

    async def close(self) -> None:
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        for tracer in list(self._tracers.values()):
            tracer.shutdown()
        self._tracers.clear()
        for _, saver_cm in list(self._runtimes.values()):
            try:
                await saver_cm.__aexit__(None, None, None)
            except Exception:
                pass
        self._runtimes.clear()
