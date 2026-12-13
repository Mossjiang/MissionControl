from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Awaitable, Callable

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from app.api.context import InvalidAction
from app.config.loader import ProjectRegistry, ProjectNotFound
from app.config.locator import jira_project_key
from app.evaluation.tracing import TracingSession
from app.events.projection import summarize_run
from app.events.store import EventStore
from app.evidence.screenshots import PlaywrightCapturer, ScreenshotEvidence
from app.execution.attempt import AgentExecutor, SubprocessAgentExecutor
from app.execution.code_search import SembleSearcher
from app.execution.processes import ProcessIdentity, terminate_verified
from app.knowledge.store import KnowledgeStore
from app.orchestrator.runtime import OrchestratorRuntime
from app.routing.resolver import load_templates, validate_stage_overrides

JiraFactory = Callable[[], Awaitable[object]]
ProcessTerminator = Callable[[ProcessIdentity, list[str]], bool]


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
        process_terminator: ProcessTerminator | None = None,
        code_search: SembleSearcher | None = None,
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
        self._stop_events: dict[str, threading.Event] = {}
        self.process_terminator = process_terminator or terminate_verified
        self.code_search = code_search or SembleSearcher.discover(
            Path(__file__).resolve().parents[2], self.runs_root
        )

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

    async def start(
        self,
        ticket_key: str,
        *,
        template: str | None = None,
        stage_overrides: dict | None = None,
    ) -> dict:
        ticket_key = ticket_key.strip()
        if not ticket_key:
            raise InvalidAction("ticket key is required")
        try:
            validate_stage_overrides(stage_overrides)
        except Exception as exc:
            raise InvalidAction(str(exc)) from exc
        if template is not None:
            try:
                available = load_templates(self.templates_dir)
            except Exception as exc:
                raise InvalidAction(str(exc)) from exc
            if template not in available:
                raise InvalidAction(f"unknown template: {template}")
        run_id = self._unique_run_id(ticket_key)
        run_dir = self.runs_root / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        self._append(
            run_id,
            "session_created",
            {
                "ticket_key": ticket_key,
                "status": "starting",
                "template_override": template,
                "stage_overrides": stage_overrides or {},
            },
        )
        stop_event = threading.Event()
        self._stop_events[run_id] = stop_event
        task = asyncio.create_task(
            self._start_session(
                run_id,
                ticket_key,
                run_dir,
                stop_event=stop_event,
                template_override=template,
                stage_overrides=stage_overrides,
            )
        )
        self._tasks[run_id] = task
        task.add_done_callback(
            lambda finished: self._tasks.pop(run_id, None)
            if self._tasks.get(run_id) is finished
            else None
        )
        return {"run_id": run_id, "status": "starting", "interrupt": []}

    async def _start_session(
        self,
        run_id: str,
        ticket_key: str,
        run_dir: Path,
        *,
        stop_event: threading.Event,
        template_override: str | None = None,
        stage_overrides: dict | None = None,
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
            if stop_event.is_set():
                self._append(
                    run_id,
                    "run_stopped",
                    {
                        "reason": "user_stopped",
                        "stage": "starting",
                        "agent_terminated": False,
                    },
                    stage="starting",
                )
                return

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
                stop_event=stop_event,
                code_search=self.code_search,
            )
            self._runtimes[run_id] = (runtime, saver_cm)
            self._tracers[run_id] = tracer
            registered = True
            result = await runtime.invoke(
                ticket,
                run_id=run_id,
                run_dir=run_dir,
                template_override=template_override,
                stage_overrides=stage_overrides,
            )
            if stop_event.is_set() and result.get("__interrupt__"):
                # The stop request raced with a gate transition.  Resolve the
                # just-opened gate as abort instead of leaving it open under a
                # "stopping" status.
                try:
                    result = await runtime.resume(run_id, {"action": "abort"})
                except Exception as exc:
                    self._append(
                        run_id,
                        "action_failed",
                        {"action": "stop", "reason": str(exc)[:2000]},
                    )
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

    async def limit_continue(
        self, run_id: str, decision: dict | None = None
    ) -> None:
        value = {**(decision or {}), "action": "continue"}
        await self._schedule_resume(run_id, value, "limit-continue")

    async def limit_restart(
        self, run_id: str, decision: dict | None = None
    ) -> None:
        value = {**(decision or {}), "action": "restart-summary"}
        await self._schedule_resume(run_id, value, "limit-restart")

    async def abort(self, run_id: str) -> None:
        await self._schedule_resume(run_id, {"action": "abort"}, "abort")

    async def stop(self, run_id: str) -> None:
        summary = summarize_run(self.event_store, run_id)
        if summary is None:
            raise InvalidAction(f"run not found: {run_id}")
        if summary.status in ("done", "blocked"):
            raise InvalidAction("run is not running")

        entry = self._runtimes.get(run_id)
        task = self._tasks.get(run_id)
        stop_event = self._stop_events.get(run_id)

        if task is not None and not task.done():
            if stop_event is not None:
                if stop_event.is_set():
                    return
                stop_event.set()
            runtime = entry[0] if entry is not None else None
            request_stop = getattr(runtime, "request_stop", None)
            if callable(request_stop):
                request_stop()
            self._append(
                run_id,
                "run_stop_requested",
                {
                    "reason": "user_requested",
                    "stage": summary.stage,
                },
                stage=summary.stage,
            )
            return

        if summary.status in ("planned", "waiting_retry", "waiting_limit"):
            await self.abort(run_id)
            return

        if stop_event is not None:
            stop_event.set()
        self._append(
            run_id,
            "run_stopped",
            {
                "reason": "no_active_runtime",
                "stage": summary.stage,
                "agent_terminated": False,
            },
            stage=summary.stage,
        )

    def reconcile_interrupted_runs(self, run_ids: list[str]) -> None:
        """Mark runs left mid-attempt by a previous process, killing verified agents."""

        for run_id in run_ids:
            events = self.event_store.list_events(run_id)
            if not events or events[-1].type == "run_stopped":
                continue
            attempt_id = None
            stage = next(
                (event.stage for event in reversed(events) if event.stage),
                None,
            )
            identity: ProcessIdentity | None = None
            for event in reversed(events):
                if event.type != "agent_started":
                    continue
                candidate = event.attempt_id or (event.payload or {}).get(
                    "attempt_id"
                )
                finished = any(
                    later.seq > event.seq
                    and later.type in ("attempt_finished", "test_finished")
                    and (
                        not candidate
                        or later.attempt_id == candidate
                        or (later.payload or {}).get("attempt_id") == candidate
                    )
                    for later in events
                )
                if finished:
                    break
                payload = event.payload or {}
                pid = payload.get("pid")
                start_ticks = payload.get("start_ticks")
                if isinstance(pid, int) and pid > 0 and isinstance(
                    start_ticks, int
                ):
                    pgid = payload.get("pgid")
                    identity = ProcessIdentity(
                        pid=pid,
                        pgid=pgid if isinstance(pgid, int) else pid,
                        start_ticks=start_ticks,
                    )
                attempt_id = candidate if isinstance(candidate, str) else None
                stage = event.stage or payload.get("stage") or stage
                break

            terminated = False
            if identity is not None:
                markers = [
                    text
                    for text in (run_id, attempt_id)
                    if isinstance(text, str) and text
                ]
                try:
                    terminated = bool(self.process_terminator(identity, markers))
                except Exception:
                    terminated = False
            self._append(
                run_id,
                "run_stopped",
                {
                    "reason": "backend_restart",
                    "stage": stage,
                    "attempt_id": attempt_id,
                    "agent_pid": identity.pid if identity else None,
                    "agent_terminated": terminated,
                },
                stage=stage,
                attempt_id=attempt_id,
            )

    async def close(self) -> None:
        for stop_event in self._stop_events.values():
            stop_event.set()
        for runtime, _ in self._runtimes.values():
            request_stop = getattr(runtime, "request_stop", None)
            if callable(request_stop):
                request_stop("server_shutdown")
        tasks = list(self._tasks.values())
        if tasks:
            _done, pending = await asyncio.wait(tasks, timeout=15)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        self._tasks.clear()
        self._stop_events.clear()
        for tracer in list(self._tracers.values()):
            tracer.shutdown()
        self._tracers.clear()
        for _, saver_cm in list(self._runtimes.values()):
            try:
                await saver_cm.__aexit__(None, None, None)
            except Exception:
                pass
        self._runtimes.clear()
