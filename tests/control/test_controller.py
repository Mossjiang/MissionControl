import asyncio
from pathlib import Path

import pytest

from app.control.controller import JiraRunController
from app.events.store import EventStore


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
