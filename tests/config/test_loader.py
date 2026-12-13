from pathlib import Path

import pytest

from app.config.loader import ConfigError, ProjectNotFound, load_registry
from app.config.models import Runtime

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "projects.yaml"


def test_loads_both_pilot_projects() -> None:
    registry = load_registry(FIXTURE)

    assert set(registry.projects) == {"DEMO_PROJECT", "DEMO_MULTI"}
    group = registry.get("DEMO_PROJECT")
    assert set(group.components) == {"java", "dotnet", "web"}
    assert group.components["java"].runtime is Runtime.windows
    assert group.components["web"].depends_on == ["dotnet"]
    assert group.toolchain["mvn"].endswith("mvn.cmd")
    assert group.code_search.enabled is True
    assert group.code_search.top_k == 10


def test_loads_multi_repo_components_with_source_paths() -> None:
    registry = load_registry(FIXTURE)

    nova = registry.get("DEMO_MULTI")
    assert nova.vcs == "multi-repo"
    assert nova.components["backend"].source_path.endswith("backend")
    assert nova.components["frontend"].runtime is Runtime.wsl
    assert nova.components["frontend"].tests == []


def test_resolves_project_by_jira_key() -> None:
    registry = load_registry(FIXTURE)

    assert registry.resolve_by_jira_key("DEMO_PROJECT_KEY").repo_path == "/mnt/d/workdir/demo-project"


def test_unknown_jira_key_raises() -> None:
    registry = load_registry(FIXTURE)

    with pytest.raises(ProjectNotFound, match="UNKNOWN"):
        registry.resolve_by_jira_key("UNKNOWN")


def test_duplicate_jira_key_is_rejected(tmp_path: Path) -> None:
    config = FIXTURE.read_text(encoding="utf-8").replace(
        'jira_projects: ["DEMO_MULTI"]', 'jira_projects: ["DEMO_PROJECT_KEY"]'
    )
    path = tmp_path / "duplicate.yaml"
    path.write_text(config, encoding="utf-8")

    with pytest.raises(ConfigError, match="DEMO_PROJECT_KEY"):
        load_registry(path)


def test_dependency_cycle_is_rejected(tmp_path: Path) -> None:
    config = FIXTURE.read_text(encoding="utf-8").replace(
        "depends_on: [dotnet]", "depends_on: [web]"
    )
    path = tmp_path / "cycle.yaml"
    path.write_text(config, encoding="utf-8")

    with pytest.raises(ConfigError, match="cycle|循环"):
        load_registry(path)


def test_multi_repo_component_requires_source_path(tmp_path: Path) -> None:
    config = FIXTURE.read_text(encoding="utf-8").replace(
        "        source_path: /mnt/d/workdir/demo-nova-sandbox/backend\n", ""
    )
    path = tmp_path / "missing-source.yaml"
    path.write_text(config, encoding="utf-8")

    with pytest.raises(ConfigError, match="source_path"):
        load_registry(path)


def test_invalid_runtime_is_rejected(tmp_path: Path) -> None:
    config = FIXTURE.read_text(encoding="utf-8").replace(
        "        runtime: wsl", "        runtime: linux"
    )
    path = tmp_path / "bad-runtime.yaml"
    path.write_text(config, encoding="utf-8")

    with pytest.raises(ConfigError):
        load_registry(path)


def test_malformed_yaml_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "broken.yaml"
    path.write_text("projects: [", encoding="utf-8")

    with pytest.raises(ConfigError, match="YAML"):
        load_registry(path)
