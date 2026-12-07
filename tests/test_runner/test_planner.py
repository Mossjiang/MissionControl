from pathlib import Path

import pytest

from app.config.loader import load_registry
from app.test_runner.planner import PlanError, plan

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "projects.yaml"


@pytest.fixture()
def registry():
    return load_registry(FIXTURE)


def test_affected_java_only(registry) -> None:
    project = registry.get("DEMO_PROJECT")

    result = plan(project, ["src.java/erp/pom.xml"])

    assert [component.name for component in result.components] == ["java"]
    java = result.components[0]
    assert java.run_tests is True
    assert [check.phase for check in java.checks] == ["build", "test", "test"]


def test_affected_dotnet_includes_dependent_web(registry) -> None:
    project = registry.get("DEMO_PROJECT")

    result = plan(project, ["src.dotnet/DemoApp.sln"])

    assert [component.name for component in result.components] == ["dotnet", "web"]
    dotnet, web = result.components
    assert dotnet.run_tests is True
    assert web.run_tests is True


def test_web_only_includes_dotnet_build_prerequisite(registry) -> None:
    project = registry.get("DEMO_PROJECT")

    result = plan(project, ["src.web/DemoApp.sln"])

    assert [component.name for component in result.components] == ["dotnet", "web"]
    dotnet, web = result.components
    assert dotnet.run_tests is False
    assert {check.phase for check in dotnet.checks} == {"build"}
    assert web.run_tests is True


def test_unknown_path_falls_back_to_all(registry) -> None:
    project = registry.get("DEMO_PROJECT")

    result = plan(project, ["docs/readme.md"])

    assert result.reason == "fallback: all"
    assert {component.name for component in result.components} == {
        "java",
        "dotnet",
        "web",
    }


def test_empty_changes_falls_back_to_all(registry) -> None:
    project = registry.get("DEMO_PROJECT")

    result = plan(project, [])

    assert result.reason == "fallback: all"
    assert len(result.components) == 3


def test_all_mode_ignores_changed_files(registry) -> None:
    project = registry.get("DEMO_PROJECT").model_copy(
        update={"test_matrix": registry.get("DEMO_PROJECT").test_matrix.model_copy(update={"mode": "all"})}
    )

    result = plan(project, ["src.java/erp/pom.xml"])

    assert result.reason == "all"
    assert {component.name for component in result.components} == {
        "java",
        "dotnet",
        "web",
    }


def test_requires_marks_optional_check_skipped(registry) -> None:
    project = registry.get("DEMO_PROJECT")

    result = plan(project, ["src.java/erp/pom.xml"], available=set())

    java = result.components[0]
    full = next(check for check in java.checks if check.name == "full")
    smoke = next(check for check in java.checks if check.name == "unit-smoke")
    assert full.skip_reason == "missing: oracle"
    assert smoke.skip_reason is None


def test_requires_satisfied_does_not_skip(registry) -> None:
    project = registry.get("DEMO_PROJECT")

    result = plan(project, ["src.java/erp/pom.xml"], available={"oracle"})

    java = result.components[0]
    assert all(check.skip_reason is None for check in java.checks)


def test_rejects_path_traversal(registry) -> None:
    project = registry.get("DEMO_PROJECT")

    with pytest.raises(PlanError, match="relative"):
        plan(project, ["../etc/passwd"])
