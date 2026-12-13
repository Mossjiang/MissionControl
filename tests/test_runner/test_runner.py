import json
from pathlib import Path

import pytest

from app.config.models import Runtime
from app.execution.runtime import CommandResult
from app.test_runner.planner import ComponentPlan, PlannedCheck, TestPlan
from app.test_runner.runner import TestRunner


def check(
    name: str,
    command: str,
    *,
    phase: str = "build",
    required: bool = True,
    timeout_sec: int = 10,
    cwd: str | None = None,
    skip_reason: str | None = None,
) -> PlannedCheck:
    return PlannedCheck(
        component="c",
        phase=phase,
        name=name,
        cwd=cwd,
        command=command,
        required=required,
        timeout_sec=timeout_sec,
        requires=(),
        skip_reason=skip_reason,
    )


def plan(*checks: PlannedCheck, component: str = "c", runtime: Runtime = Runtime.wsl) -> TestPlan:
    return TestPlan(
        components=(
            ComponentPlan(
                name=component,
                path=".",
                runtime=runtime,
                run_tests=True,
                checks=checks,
            ),
        ),
        reason="test",
    )


def test_runs_checks_in_order_and_passes(tmp_path: Path) -> None:
    runner = TestRunner()
    result = runner.run(
        plan(check("build", "echo build"), check("test", "echo test", phase="test")),
        workspace_root=tmp_path,
        artifacts_dir=tmp_path / "artifacts",
    )

    assert result.passed is True
    assert [item.status for item in result.checks] == ["passed", "passed"]
    assert [item.phase for item in result.checks] == ["build", "test"]
    assert (tmp_path / "artifacts" / "c-build-build.log").exists()


def test_required_failure_blocks(tmp_path: Path) -> None:
    runner = TestRunner()

    result = runner.run(
        plan(check("build", "false")),
        workspace_root=tmp_path,
        artifacts_dir=tmp_path / "artifacts",
    )

    assert result.passed is False
    assert result.blocked is False
    assert result.checks[0].status == "failed"
    assert "build" in result.reason


def test_optional_failure_does_not_block(tmp_path: Path) -> None:
    runner = TestRunner()

    result = runner.run(
        plan(
            check("build", "true"),
            check("optional", "false", phase="test", required=False),
        ),
        workspace_root=tmp_path,
        artifacts_dir=tmp_path / "artifacts",
    )

    assert result.passed is True
    assert result.checks[1].status == "failed"


def test_skipped_required_check_blocks(tmp_path: Path) -> None:
    runner = TestRunner()

    result = runner.run(
        plan(check("full", "true", required=True, skip_reason="missing: oracle")),
        workspace_root=tmp_path,
        artifacts_dir=tmp_path / "artifacts",
    )

    assert result.passed is False
    assert result.blocked is True
    assert result.checks[0].status == "skipped"
    assert result.checks[0].skip_reason == "missing: oracle"
    assert "skipped" in result.reason


def test_timeout_marks_failed(tmp_path: Path) -> None:
    runner = TestRunner()

    result = runner.run(
        plan(check("slow", "sleep 2", timeout_sec=1)),
        workspace_root=tmp_path,
        artifacts_dir=tmp_path / "artifacts",
    )

    assert result.checks[0].status == "failed"
    assert result.checks[0].detail == "timeout"
    assert result.passed is False


def test_missing_build_tool_is_structured(tmp_path: Path) -> None:
    class MissingToolRuntime:
        def run(self, command: str, **kwargs):
            return CommandResult(
                runtime="windows",
                command=command,
                cwd=kwargs.get("cwd"),
                status="failed",
                exit_code=1,
                stdout="",
                stderr="The term 'msbuild' is not recognized as the name of a cmdlet",
                duration_ms=1,
            )

    runner = TestRunner(runtime_factory=lambda name, toolchain: MissingToolRuntime())
    result = runner.run(
        plan(check("build", "msbuild x.sln"), runtime=Runtime.windows),
        workspace_root=tmp_path,
        artifacts_dir=tmp_path / "artifacts",
    )

    check_result = result.checks[0]
    assert result.passed is False
    assert check_result.status == "failed"
    assert check_result.failure_class == "tool_missing"
    assert check_result.detail and check_result.detail.startswith("tool_missing:")
    assert "msbuild" in check_result.detail


def test_toolchain_is_passed_to_the_runtime_factory(tmp_path: Path) -> None:
    seen: list[dict[str, str] | None] = []

    class OkRuntime:
        def run(self, command: str, **kwargs):
            return CommandResult(
                runtime="wsl",
                command=command,
                cwd=kwargs.get("cwd"),
                status="success",
                exit_code=0,
                stdout="",
                stderr="",
                duration_ms=1,
            )

    def factory(name: str, toolchain):
        seen.append(toolchain)
        return OkRuntime()

    toolchain = {"msbuild": r"C:\tools\MSBuild\Current\Bin\MSBuild.exe"}
    runner = TestRunner(runtime_factory=factory)
    result = runner.run(
        plan(check("build", "msbuild x.sln")),
        workspace_root=tmp_path,
        toolchain=toolchain,
    )

    assert result.passed is True
    assert seen == [toolchain]


def test_cwd_is_relative_to_component(tmp_path: Path) -> None:
    (tmp_path / "sub").mkdir()
    runner = TestRunner()

    result = runner.run(
        plan(check("pwd", "pwd", cwd="sub")),
        workspace_root=tmp_path,
        artifacts_dir=tmp_path / "artifacts",
    )

    assert result.passed is True
    assert result.checks[0].log_path


def test_report_serializes_json_and_markdown(tmp_path: Path) -> None:
    runner = TestRunner()
    result = runner.run(
        plan(check("build", "true")),
        workspace_root=tmp_path,
        artifacts_dir=tmp_path / "artifacts",
    )

    json_path = result.write_json(tmp_path / "report.json")
    markdown = result.to_markdown()

    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["passed"] is True
    assert payload["checks"][0]["status"] == "passed"
    assert "# Test Report" in markdown
    assert "build" in markdown


def test_uses_runtime_for_each_component(tmp_path: Path) -> None:
    calls: list[str] = []

    class FakeRuntime:
        def __init__(self, name: str) -> None:
            self.name = name

        def run(self, command: str, **kwargs):
            calls.append(self.name)
            return CommandResult(
                runtime=self.name,
                command=command,
                cwd=kwargs.get("cwd"),
                status="success",
                exit_code=0,
                stdout="",
                stderr="",
                duration_ms=1,
            )

    def factory(name: str, toolchain):
        return FakeRuntime(name)

    test_plan = TestPlan(
        components=(
            ComponentPlan(
                name="win",
                path="win",
                runtime=Runtime.windows,
                run_tests=True,
                checks=(check("build", "true"),),
            ),
            ComponentPlan(
                name="wsl",
                path="wsl",
                runtime=Runtime.wsl,
                run_tests=True,
                checks=(check("build", "true"),),
            ),
        ),
        reason="test",
    )
    (tmp_path / "win").mkdir()
    (tmp_path / "wsl").mkdir()

    runner = TestRunner(runtime_factory=factory)
    result = runner.run(test_plan, workspace_root=tmp_path)

    assert result.passed is True
    assert calls == ["windows", "wsl"]


def test_missing_component_directory_fails(tmp_path: Path) -> None:
    runner = TestRunner()

    result = runner.run(
        plan(check("build", "true")),
        workspace_root=tmp_path / "missing",
        artifacts_dir=tmp_path / "artifacts",
    )

    assert result.passed is False
    assert result.checks[0].status == "failed"
    assert "cwd" in (result.checks[0].detail or "")
