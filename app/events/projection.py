from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from app.events.models import Event
from app.events.store import EventStore


@dataclass(frozen=True)
class RunSummary:
    run_id: str
    status: str
    stage: str | None
    template: str | None
    sensitive: bool
    updated_at: str
    attempts: int
    last_event_type: str
    project_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def summarize_events(events: list[Event]) -> RunSummary:
    if not events:
        raise ValueError("cannot summarize an empty run")
    status = "unknown"
    stage: str | None = None
    template: str | None = None
    sensitive = False
    attempts = 0
    project_id: str | None = None
    for event in events:
        payload = event.payload or {}
        if event.type == "routing_resolved":
            template = payload.get("template")
            sensitive = bool(payload.get("sensitive"))
        elif event.type == "attempt_started":
            status = "in_progress"
            stage = event.stage or payload.get("stage") or stage
        elif event.type == "attempt_finished":
            attempts += 1
            stage = event.stage or payload.get("stage") or stage
            if payload.get("cancelled"):
                status = "stopping"
            elif payload.get("accepted"):
                status = "in_progress"
            elif payload.get("limit_kind"):
                status = "waiting_limit"
            else:
                status = "waiting_retry"
        elif event.type == "test_finished":
            stage = "test"
            if payload.get("cancelled"):
                status = "stopping"
            else:
                status = "in_progress" if payload.get("accepted") else "waiting_retry"
        elif event.type == "jira_sync":
            status = "done" if payload.get("status") == "jira_done" else "blocked"
        elif event.type == "retrospect":
            status = "done"
        elif event.type == "session_created":
            status = "starting"
        elif event.type == "gate_opened":
            stage = event.stage or payload.get("stage") or stage
            gate = payload.get("gate")
            if gate == "plan":
                status = "planned"
            elif gate == "limit":
                status = "waiting_limit"
            else:
                status = "waiting_retry"
        elif event.type == "gate_resolved":
            action = payload.get("action")
            status = "blocked" if action in ("abort", "reject") else "in_progress"
        elif event.type == "run_stop_requested":
            status = "stopping"
            stage = event.stage or payload.get("stage") or stage
        elif event.type == "run_stopped":
            status = "blocked"
            stage = event.stage or payload.get("stage") or stage
        elif event.type in ("session_failed", "action_failed"):
            status = "blocked"
        elif event.type == "project_resolved":
            value = payload.get("project_id")
            if isinstance(value, str) and value.strip():
                project_id = value.strip()
        stage = event.stage or stage
    last = events[-1]
    return RunSummary(
        run_id=last.run_id,
        status=status,
        stage=stage,
        template=template,
        sensitive=sensitive,
        updated_at=last.created_at,
        attempts=attempts,
        last_event_type=last.type,
        project_id=project_id,
    )


def summarize_run(store: EventStore, run_id: str) -> RunSummary | None:
    events = store.list_events(run_id)
    if not events:
        return None
    return summarize_events(events)


def list_runs(store: EventStore) -> list[RunSummary]:
    summaries = []
    for run_id in store.list_run_ids():
        summary = summarize_run(store, run_id)
        if summary is not None:
            summaries.append(summary)
    return summaries
