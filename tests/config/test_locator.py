from pathlib import Path

import pytest

from app.config.loader import load_registry
from app.config.locator import LocatorError, ProjectLocator

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "projects.yaml"


def test_resolves_mapped_jira_key() -> None:
    locator = ProjectLocator(load_registry(FIXTURE), projects_path=FIXTURE)

    project = locator.resolve_for_issue("DEMO_PROJECT_KEY-123")

    assert project is not None
    assert project.repo_path == "/mnt/d/workdir/demo-project"


def test_unknown_key_returns_question_with_candidates() -> None:
    locator = ProjectLocator(load_registry(FIXTURE), projects_path=FIXTURE)

    project = locator.resolve_for_issue("UNKNOWN-1")
    question = locator.question("UNKNOWN-1")

    assert project is None
    assert question["type"] == "project_unresolved"
    assert {candidate["project_id"] for candidate in question["candidates"]} == {
        "DEMO_PROJECT",
        "DEMO_MULTI",
    }
    assert "UNKNOWN" in question["jira_key"]


def test_confirm_persists_mapping(tmp_path: Path) -> None:
    config = tmp_path / "projects.yaml"
    config.write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
    locator = ProjectLocator(load_registry(config), projects_path=config)

    locator.confirm("DEMO_MULTI", "NOVA2")

    reloaded = load_registry(config)
    assert reloaded.resolve_by_jira_key("NOVA2").repo_path.endswith("demo-project-nova")
    assert locator.resolve_for_issue("NOVA2-1") is not None


def test_confirm_rejects_duplicate_key(tmp_path: Path) -> None:
    config = tmp_path / "projects.yaml"
    config.write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
    locator = ProjectLocator(load_registry(config), projects_path=config)

    with pytest.raises(LocatorError, match="already mapped"):
        locator.confirm("DEMO_MULTI", "DEMO_PROJECT_KEY")


def test_confirm_requires_path() -> None:
    locator = ProjectLocator(load_registry(FIXTURE))

    with pytest.raises(LocatorError, match="projects path"):
        locator.confirm("DEMO_MULTI", "NOVA3")
