import asyncio
import threading
from pathlib import Path

import pytest

from app.api.context import InvalidAction
from app.control.controller import JiraRunController
from app.events.store import EventStore
from app.execution.processes import ProcessIdentity


def build_controller(tmp_path: Path, event_store: EventStore, jira_factory):
    return JiraRunController(
        registry=object(),
        projects_path=tmp_path / "projects.yaml",
        runs_root=tmp_path / "runs",
        event_store=event_store,
        jira_factory=jira_factory,
        templates_dir=tmp_path / "templates",
    )


@pytest.mark.asyncio
async def test_start_reserves_session_before_jira_read(tmp_path: Path) -> None:
    store = EventStore(tmp_path / "events.sqlite")
    release = asyncio.Event()

    class SlowJira:
        async def get_issue(self, key: str):
            await release.wait()
            raise RuntimeError("jira unavailable")

    async def factory():
        return SlowJira()

    controller = build_controller(tmp_path, store, factory)
    result = await controller.start("DEMO-1")

    assert result["status"] == "starting"
    events = store.list_events("DEMO-1")
    assert [event.type for event in events] == ["session_created"]
    task = controller._tasks["DEMO-1"]
    release.set()
    await task
    events = store.list_events("DEMO-1")
    assert events[-1].type == "session_failed"
    assert "jira unavailable" in events[-1].payload["reason"]
    await controller.close()


@pytest.mark.asyncio
async def test_start_rejects_unknown_template_before_creating_session(
    tmp_path: Path,
) -> None:
    store = EventStore(tmp_path / "events.sqlite")
    templates = tmp_path / "templates"
    templates.mkdir()
    (templates / "standard.yaml").write_text(
        """\
name: standard
sensitivity: standard
internal_only: false
orchestrator:
  provider: anthropic
  model: test-model
  internal: false
stages:
  plan:
    agent: claude-code
    provider: anthropic
    model: test-model
    internal: false
  dev:
    agent: claude-code
    provider: anthropic
    model: test-model
    internal: false
  test:
    agent: claude-code
    provider: anthropic
    model: test-model
    internal: false
""",
        encoding="utf-8",
    )
    controller = build_controller(tmp_path, store, None)

    with pytest.raises(InvalidAction, match="unknown template"):
        await controller.start("DEMO-1", template="missing")

    assert store.list_events("DEMO-1") == []
    await controller.close()


@pytest.mark.asyncio
async def test_actions_return_before_agent_work(tmp_path: Path) -> None:
    store = EventStore(tmp_path / "events.sqlite")
    release = asyncio.Event()

    class SlowRuntime:
        async def resume(self, run_id: str, value):
            await release.wait()
            return {"status": "done"}

    controller = build_controller(tmp_path, store, None)
    controller._runtimes["DEMO-1"] = (SlowRuntime(), object())

    await controller.approve("DEMO-1")
    task = controller._tasks["DEMO-1"]
    assert not task.done()

    release.set()
    await task
    assert task.done()
    await controller.close()


@pytest.mark.asyncio
async def test_stop_active_run_signals_runtime_and_returns_immediately(
    tmp_path: Path,
) -> None:
    store = EventStore(tmp_path / "events.sqlite")
    store.append(
        "DEMO-1",
        "attempt_started",
        {"stage": "plan"},
        stage="plan",
        attempt_id="plan-1",
    )

    class FakeRuntime:
        def __init__(self) -> None:
            self.stop_called = False

        def request_stop(self, reason: str = "user_stopped") -> None:
            self.stop_called = True

    runtime = FakeRuntime()
    controller = build_controller(tmp_path, store, None)
    controller._runtimes["DEMO-1"] = (runtime, object())
    controller._stop_events["DEMO-1"] = threading.Event()
    release = asyncio.Event()

    async def wait_for_release() -> None:
        await release.wait()

    task = asyncio.create_task(wait_for_release())
    controller._tasks["DEMO-1"] = task

    await controller.stop("DEMO-1")

    assert runtime.stop_called is True
    assert controller._stop_events["DEMO-1"].is_set()
    assert store.list_events("DEMO-1")[-1].type == "run_stop_requested"

    release.set()
    await task
    await controller.close()


@pytest.mark.asyncio
async def test_stop_at_a_gate_falls_back_to_abort(tmp_path: Path) -> None:
    store = EventStore(tmp_path / "events.sqlite")
    store.append(
        "DEMO-1",
        "attempt_started",
        {"stage": "plan"},
        stage="plan",
        attempt_id="plan-1",
    )
    store.append(
        "DEMO-1",
        "gate_opened",
        {"gate": "retry", "stage": "plan"},
        stage="plan",
        attempt_id="plan-1",
    )

    class FakeRuntime:
        def __init__(self) -> None:
            self.values: list[dict] = []

        async def resume(self, run_id: str, value: dict) -> dict:
            self.values.append(value)
            return {"status": "blocked"}

    runtime = FakeRuntime()
    controller = build_controller(tmp_path, store, None)
    controller._runtimes["DEMO-1"] = (runtime, object())

    await controller.stop("DEMO-1")
    task = controller._tasks["DEMO-1"]
    await task

    assert runtime.values == [{"action": "abort"}]
    await controller.close()


@pytest.mark.asyncio
async def test_stop_without_live_runtime_marks_run_stopped(tmp_path: Path) -> None:
    store = EventStore(tmp_path / "events.sqlite")
    store.append(
        "DEMO-1",
        "attempt_started",
        {"stage": "dev"},
        stage="dev",
        attempt_id="dev-1",
    )
    controller = build_controller(tmp_path, store, None)

    await controller.stop("DEMO-1")

    event = store.list_events("DEMO-1")[-1]
    assert event.type == "run_stopped"
    assert event.payload["reason"] == "no_active_runtime"
    assert event.payload["agent_terminated"] is False
    await controller.close()


@pytest.mark.asyncio
async def test_close_sets_stop_events_and_waits_for_active_tasks(
    tmp_path: Path,
) -> None:
    store = EventStore(tmp_path / "events.sqlite")
    controller = build_controller(tmp_path, store, None)
    stop_event = threading.Event()
    controller._stop_events["DEMO-1"] = stop_event

    async def wait_for_stop() -> None:
        while not stop_event.is_set():
            await asyncio.sleep(0.01)

    task = asyncio.create_task(wait_for_stop())
    controller._tasks["DEMO-1"] = task

    await controller.close()

    assert stop_event.is_set()
    assert task.done()


def test_reconcile_terminates_recorded_agent_and_marks_run_stopped(
    tmp_path: Path,
) -> None:
    store = EventStore(tmp_path / "events.sqlite")
    store.append(
        "DEMO-1",
        "attempt_started",
        {"stage": "plan"},
        stage="plan",
        attempt_id="plan-1",
    )
    store.append(
        "DEMO-1",
        "agent_started",
        {
            "stage": "plan",
            "attempt_id": "plan-1",
            "pid": 4321,
            "pgid": 4321,
            "start_ticks": 99,
        },
        stage="plan",
        attempt_id="plan-1",
    )
    seen: list[tuple[ProcessIdentity, list[str]]] = []

    def terminator(identity: ProcessIdentity, markers: list[str]) -> bool:
        seen.append((identity, markers))
        return True

    controller = JiraRunController(
        registry=object(),
        projects_path=tmp_path / "projects.yaml",
        runs_root=tmp_path / "runs",
        event_store=store,
        jira_factory=None,
        templates_dir=tmp_path / "templates",
        process_terminator=terminator,
    )

    controller.reconcile_interrupted_runs(["DEMO-1"])

    assert seen == [
        (ProcessIdentity(pid=4321, pgid=4321, start_ticks=99), ["DEMO-1", "plan-1"])
    ]
    event = store.list_events("DEMO-1")[-1]
    assert event.type == "run_stopped"
    assert event.payload["reason"] == "backend_restart"
    assert event.payload["agent_terminated"] is True


@pytest.mark.asyncio
async def test_stop_rejects_finished_runs(tmp_path: Path) -> None:
    store = EventStore(tmp_path / "events.sqlite")
    store.append("DEMO-1", "retrospect", {}, stage="test")
    controller = build_controller(tmp_path, store, None)

    with pytest.raises(InvalidAction, match="not running"):
        await controller.stop("DEMO-1")
