from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from app.config.models import CheckConfig, ProjectConfig, Runtime


class PlanError(ValueError):
    """Raised when a component test plan cannot be built."""


@dataclass(frozen=True)
class PlannedCheck:
    component: str
    phase: Literal["build", "test"]
    name: str
    cwd: str | None
    command: str
    required: bool
    timeout_sec: int
    requires: tuple[str, ...]
    skip_reason: str | None = None


@dataclass(frozen=True)
class ComponentPlan:
    name: str
    path: str
    runtime: Runtime
    run_tests: bool
    checks: tuple[PlannedCheck, ...]


@dataclass(frozen=True)
class TestPlan:
    __test__ = False

    components: tuple[ComponentPlan, ...]
    reason: str


def _select_components(
    project: ProjectConfig, changed_files: list[str]
) -> tuple[set[str], str]:
    if project.test_matrix.mode == "all":
        return set(project.components), "all"
    if not changed_files:
        return set(project.components), "fallback: all"

    selected: set[str] = set()
    for raw in changed_files:
        path = Path(raw)
        if path.is_absolute() or ".." in path.parts:
            raise PlanError(
                f"changed paths must be relative and stay inside the project: {raw}"
            )
        relative = path.as_posix()
        matches = [
            name
            for name, component in project.components.items()
            if relative == component.path
            or relative.startswith(component.path.rstrip("/") + "/")
        ]
        if not matches:
            return set(project.components), "fallback: all"
        selected.add(max(matches, key=lambda name: len(project.components[name].path)))
    if not selected:
        return set(project.components), "fallback: all"
    return selected, "affected"


def _add_dependents(project: ProjectConfig, selected: set[str]) -> None:
    changed = True
    while changed:
        changed = False
        for name, component in project.components.items():
            if name in selected:
                continue
            if any(dependency in selected for dependency in component.depends_on):
                selected.add(name)
                changed = True


def _transitive_dependencies(project: ProjectConfig, name: str) -> set[str]:
    found: set[str] = set()

    def visit(component_name: str) -> None:
        for dependency in project.components[component_name].depends_on:
            if dependency in found:
                continue
            found.add(dependency)
            visit(dependency)

    visit(name)
    return found


def _planned_check(
    component_name: str,
    phase: Literal["build", "test"],
    check: CheckConfig,
    available: set[str],
) -> PlannedCheck:
    missing = [requirement for requirement in check.requires if requirement not in available]
    return PlannedCheck(
        component=component_name,
        phase=phase,
        name=check.name,
        cwd=check.cwd,
        command=check.command,
        required=check.required,
        timeout_sec=check.timeout_sec,
        requires=tuple(check.requires),
        skip_reason=("missing: " + ", ".join(missing)) if missing else None,
    )


def plan(
    project: ProjectConfig,
    changed_files: list[str],
    available: set[str] | None = None,
) -> TestPlan:
    available = set(available or [])
    selected, reason = _select_components(project, changed_files)
    if project.test_matrix.include_dependents:
        _add_dependents(project, selected)

    prerequisites: set[str] = set()
    for name in selected:
        prerequisites |= _transitive_dependencies(project, name)
    required_components = selected | prerequisites

    order = [
        name for name in project.topological_order() if name in required_components
    ]
    components: list[ComponentPlan] = []
    for name in order:
        component = project.components[name]
        run_tests = name in selected
        checks = [
            _planned_check(name, "build", check, available)
            for check in component.build
        ]
        if run_tests:
            checks.extend(
                _planned_check(name, "test", check, available)
                for check in component.tests
            )
        components.append(
            ComponentPlan(
                name=name,
                path=component.path,
                runtime=component.runtime,
                run_tests=run_tests,
                checks=tuple(checks),
            )
        )
    return TestPlan(components=tuple(components), reason=reason)
