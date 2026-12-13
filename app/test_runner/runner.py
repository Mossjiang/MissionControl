from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Literal

from app.execution.runtime import runtime_for
from app.test_runner.planner import PlannedCheck, TestPlan

CheckStatus = Literal["passed", "failed", "skipped"]


@dataclass(frozen=True)
class CheckResult:
    component: str
    name: str
    phase: Literal["build", "test"]
    required: bool
    status: CheckStatus
    exit_code: int | None
    duration_ms: int
    skip_reason: str | None = None
    detail: str | None = None
    log_path: str | None = None
    failure_class: str | None = None


@dataclass(frozen=True)
class TestReport:
    checks: tuple[CheckResult, ...]
    passed: bool
    blocked: bool
    reason: str

    def to_dict(self) -> dict:
        return asdict(self)

    def write_json(self, path: str | Path) -> Path:
        report_path = Path(path)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return report_path

    def to_markdown(self) -> str:
        lines = [
            "# Test Report",
            "",
            f"- overall: {'PASS' if self.passed else 'FAIL'}",
            f"- blocked: {self.blocked}",
            f"- reason: {self.reason}",
            "",
            "| Component | Phase | Check | Status | Required | Duration (ms) | Failure |",
            "|---|---|---|---|---|---|---|",
        ]
        for check in self.checks:
            lines.append(
                f"| {check.component} | {check.phase} | {check.name} | "
                f"{check.status} | {check.required} | {check.duration_ms} | "
                f"{check.failure_class or ''} |"
            )
        return "\n".join(lines) + "\n"


RuntimeFactory = Callable[[str, dict[str, str] | None], object]


def _default_runtime_factory(name: str, toolchain: dict[str, str] | None):
    return runtime_for(name, toolchain)


class TestRunner:
    __test__ = False

    def __init__(self, runtime_factory: RuntimeFactory | None = None) -> None:
        self.runtime_factory = runtime_factory or _default_runtime_factory

    def run(
        self,
        plan: TestPlan,
        *,
        workspace_root: str | Path,
        toolchain: dict[str, str] | None = None,
        artifacts_dir: str | Path | None = None,
        cancel_event=None,
    ) -> TestReport:
        root = Path(workspace_root)
        artifact_root = Path(artifacts_dir) if artifacts_dir else root / "artifacts"
        artifact_root.mkdir(parents=True, exist_ok=True)
        results: list[CheckResult] = []

        for component in plan.components:
            component_dir = root / component.path
            runtime = self.runtime_factory(component.runtime.value, toolchain)
            for check in component.checks:
                if check.skip_reason:
                    results.append(
                        self._result(
                            check,
                            component.name,
                            status="skipped",
                            exit_code=None,
                            duration_ms=0,
                            skip_reason=check.skip_reason,
                        )
                    )
                    continue
                result = self._run_check(
                    runtime,
                    check,
                    component.name,
                    component_dir,
                    artifact_root,
                    cancel_event,
                )
                results.append(result)

        passed = all(
            not check.required or check.status == "passed" for check in results
        )
        blocked = any(
            check.required and check.status == "skipped" for check in results
        )
        if passed:
            reason = "all required checks passed"
        elif blocked:
            names = [
                f"{check.component}:{check.name}"
                for check in results
                if check.required and check.status == "skipped"
            ]
            reason = "required check skipped: " + ", ".join(names)
        else:
            names = [
                f"{check.component}:{check.name}"
                for check in results
                if check.required and check.status == "failed"
            ]
            reason = "required check failed: " + ", ".join(names)
        return TestReport(checks=tuple(results), passed=passed, blocked=blocked, reason=reason)

    def _run_check(
        self,
        runtime,
        check: PlannedCheck,
        component_name: str,
        component_dir: Path,
        artifact_root: Path,
        cancel_event,
    ) -> CheckResult:
        cwd = component_dir / check.cwd if check.cwd else component_dir
        if not cwd.is_dir():
            return self._result(
                check,
                component_name,
                status="failed",
                exit_code=None,
                duration_ms=0,
                detail=f"cwd not found: {cwd}",
            )
        log_path = artifact_root / f"{component_name}-{check.phase}-{check.name}.log"
        command_result = runtime.run(
            check.command,
            cwd=str(cwd),
            timeout_sec=check.timeout_sec,
            cancel_event=cancel_event,
            log_path=log_path,
        )
        status: CheckStatus = (
            "passed" if command_result.status == "success" else "failed"
        )
        detail = None if status == "passed" else command_result.status
        failure_class = None
        if status == "failed":
            failure_class, detail = _classify_failure(
                command_result, default_detail=detail or "failed"
            )
        return self._result(
            check,
            component_name,
            status=status,
            exit_code=command_result.exit_code,
            duration_ms=command_result.duration_ms,
            detail=detail,
            failure_class=failure_class,
            log_path=str(log_path),
        )

    @staticmethod
    def _result(
        check: PlannedCheck,
        component_name: str,
        *,
        status: CheckStatus,
        exit_code: int | None,
        duration_ms: int,
        skip_reason: str | None = None,
        detail: str | None = None,
        failure_class: str | None = None,
        log_path: str | None = None,
    ) -> CheckResult:
        return CheckResult(
            component=component_name,
            name=check.name,
            phase=check.phase,
            required=check.required,
            status=status,
            exit_code=exit_code,
            duration_ms=duration_ms,
            skip_reason=skip_reason,
            detail=detail,
            log_path=log_path,
            failure_class=failure_class,
        )


def _first_line(text: str) -> str:
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped:
            return stripped[:500]
    return ""


def _classify_failure(
    command_result, *, default_detail: str
) -> tuple[str | None, str]:
    """Classify a failed build/test check without hiding the raw status.

    A missing MSBuild/toolchain must read as a structured ``tool_missing``
    failure.  The agent already was told not to hunt for an alternative
    compiler; the test runner reports the environment problem instead.
    """
    stderr = command_result.stderr or ""
    stdout = command_result.stdout or ""
    combined = f"{stderr}\n{stdout}".lower()
    markers = (
        "command not found",
        "is not recognized as the name of a cmdlet",
        "is not recognized as an internal or external command",
        "不是内部或外部命令",
        "无法将",
        "找不到",
    )
    if command_result.exit_code == 127 or any(
        marker in combined for marker in markers
    ):
        first = _first_line(stderr) or _first_line(stdout) or "command not found"
        return "tool_missing", f"tool_missing: {first}"
    return None, default_detail
