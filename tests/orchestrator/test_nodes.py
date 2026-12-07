from pathlib import Path

import pytest

from app.config.loader import load_registry
from app.config.locator import ProjectLocator
from app.jira.client import JiraToolError
from app.orchestrator import nodes

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "projects.yaml"


def test_ingest_resolves_known_project() -> None:
    locator = ProjectLocator(load_registry(FIXTURE), projects_path=FIXTURE)
    node = nodes.make_ingest_node(locator)

    result = node({"run_id": "run-1", "ticket": {"key": "DEMO_PROJECT_KEY-123"}})

    assert result["project_id"] == "DEMO_PROJECT"
    assert result["jira_project_key"] == "DEMO_PROJECT_KEY"


def test_ingest_pauses_and_confirms_mapping(tmp_path: Path, monkeypatch) -> None:
    config = tmp_path / "projects.yaml"
    config.write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
    locator = ProjectLocator(load_registry(config), projects_path=config)
    monkeypatch.setattr(
        nodes,
        "interrupt",
        lambda payload: {"project_id": "DEMO_PROJECT"},
    )
    node = nodes.make_ingest_node(locator)

    result = node({"run_id": "run-1", "ticket": {"key": "NEWKEY-1"}})

    assert result["project_id"] == "DEMO_PROJECT"
    assert load_registry(config).resolve_by_jira_key("NEWKEY").repo_path.endswith(
        "demo-project"
    )


class FakeJira:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[tuple[str, dict]] = []

    async def add_comment(self, issue_key: str, body: str):
        self.calls.append(("add_comment", {"issue_key": issue_key, "body": body}))
        if self.error:
            raise self.error
        return {"id": "51505"}

    async def transition(self, issue_key: str, name: str):
        self.calls.append(("transition", {"issue_key": issue_key, "name": name}))
        return {"ok": True}

    async def attach_screenshots(self, issue_key: str, paths, caption=""):
        self.calls.append(
            (
                "attach_screenshots",
                {"issue_key": issue_key, "paths": list(paths), "caption": caption},
            )
        )
        return {"attachments": ["1"]}


@pytest.mark.asyncio
async def test_jira_sync_writes_comment_transition_and_attachments() -> None:
    fake = FakeJira()
    node = nodes.make_jira_sync_node(fake, transition_name="已解决")
    state = {
        "ticket": {"key": "DEMO-1"},
        "plan": {"content": "# Plan"},
        "dev": {"accepted": True, "result_commit": "abc"},
        "test": {"accepted": True},
        "screenshots": ["/tmp/a.png"],
    }

    result = await node(state)

    assert result["status"] == "jira_done"
    assert result["jira"]["comment_id"] == "51505"
    assert result["jira"]["attachments"] == ["1"]
    assert [call[0] for call in fake.calls] == [
        "add_comment",
        "transition",
        "attach_screenshots",
    ]
    assert "DEMO-1" in fake.calls[0][1]["body"]


@pytest.mark.asyncio
async def test_jira_sync_skips_when_test_not_accepted() -> None:
    fake = FakeJira()
    node = nodes.make_jira_sync_node(fake)

    result = await node({"ticket": {"key": "DEMO-1"}, "test": {"accepted": False}})

    assert result["status"] == "jira_skipped"
    assert fake.calls == []


@pytest.mark.asyncio
async def test_jira_sync_failure_is_recorded_for_retry() -> None:
    fake = FakeJira(error=JiraToolError("jira down"))
    node = nodes.make_jira_sync_node(fake)
    state = {"ticket": {"key": "DEMO-1"}, "test": {"accepted": True}}

    result = await node(state)

    assert result["status"] == "jira_failed"
    assert result["jira"]["errors"]
    assert "jira down" in result["jira"]["errors"][0]
