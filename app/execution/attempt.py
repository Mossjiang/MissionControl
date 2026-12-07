from __future__ import annotations

import os
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import yaml

from app.execution.git_workspace import GitWorkspace, Worktree, WorkspaceError
from app.execution.manifest import (
    ArtifactManifest,
    ManifestError,
    validate_artifacts,
)
from app.execution.paths import wsl_to_win
from app.execution.runtime import CommandResult
from app.test_runner.planner import TestPlan
from app.test_runner.runner import TestReport, TestRunner


@dataclass(frozen=True)
class AgentRunSpec:
    command: list[str]
    stdin: str = ""
    env: dict[str, str] = field(default_factory=dict)
    timeout_sec: int = 1800
    runtime: str = "wsl"
    env_from_dsh: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class AttemptSpec:
    run_id: str
    attempt_id: str
    stage: str
    base_commit: str
    agent: AgentRunSpec
    artifact_dir: Path
    required_artifacts: list[str]
    test_plan: TestPlan | None = None
    test_toolchain: dict[str, str] | None = None


@dataclass(frozen=True)
class AttemptResult:
    run_id: str
    attempt_id: str
    stage: str
    accepted: bool
    reason: str
    worktree_path: str
    base_commit: str
    result_commit: str
    agent_status: str
    agent_exit_code: int | None
    manifest: ArtifactManifest | None
    test_report: TestReport | None = None


class AgentExecutor(Protocol):
    def run(
        self,
        spec: AgentRunSpec,
        *,
        cwd: Path,
        log_path: Path,
        cancel_event=None,
    ) -> CommandResult: ...


def _write_agent_log(
    log_path: Path,
    *,
    command: list[str],
    cwd: Path,
    status: str,
    exit_code: int | None,
    stdout: str,
    stderr: str,
) -> None:
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(
            "\n".join(
                [
                    "$ " + " ".join(command),
                    f"cwd: {cwd}",
                    f"status: {status} exit={exit_code}",
                    "--- stdout ---",
                    stdout,
                    "--- stderr ---",
                    stderr,
                ]
            ),
            encoding="utf-8",
        )
    except OSError:
        pass


def _kill_process(process: subprocess.Popen[str]) -> None:
    try:
        process.kill()
    except OSError:
        pass


def _dsh_credentials_path() -> Path | None:
    candidates = sorted(Path("/mnt/c/Users").glob("*/.dsh/.credentials.yaml"))
    return candidates[0] if candidates else None


def _dsh_refs(path: Path) -> dict[str, str]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    refs = data.get("refs") or {}
    return {
        str(key): str(value)
        for key, value in refs.items()
        if isinstance(value, (str, int, float))
    }


class SubprocessAgentExecutor:
    def run(
        self,
        spec: AgentRunSpec,
        *,
        cwd: Path,
        log_path: Path,
        cancel_event=None,
    ) -> CommandResult:
        if spec.runtime == "windows-dsh":
            return self._run_windows_dsh(
                spec, cwd=cwd, log_path=log_path, cancel_event=cancel_event
            )
        started = time.monotonic()
        env = {**os.environ, **spec.env} if spec.env else None
        try:
            process = subprocess.Popen(
                spec.command,
                cwd=cwd,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                start_new_session=os.name == "posix",
            )
        except FileNotFoundError as exc:
            result = CommandResult(
                runtime="agent",
                command=" ".join(spec.command),
                cwd=str(cwd),
                status="failed",
                exit_code=None,
                stdout="",
                stderr=str(exc),
                duration_ms=int((time.monotonic() - started) * 1000),
                log_path=str(log_path),
            )
            _write_agent_log(
                log_path,
                command=spec.command,
                cwd=cwd,
                status=result.status,
                exit_code=result.exit_code,
                stdout=result.stdout,
                stderr=result.stderr,
            )
            return result

        status = "success"
        stdout = ""
        stderr = ""
        first = True
        while True:
            try:
                stdout, stderr = process.communicate(
                    input=spec.stdin if first else None, timeout=0.1
                )
                break
            except subprocess.TimeoutExpired:
                first = False
                if cancel_event is not None and cancel_event.is_set():
                    status = "cancelled"
                    _kill_process(process)
                    stdout, stderr = process.communicate()
                    break
                if time.monotonic() - started >= spec.timeout_sec:
                    status = "timeout"
                    _kill_process(process)
                    stdout, stderr = process.communicate()
                    break

        exit_code = process.returncode
        if status == "success" and exit_code != 0:
            status = "failed"
        result = CommandResult(
            runtime="agent",
            command=" ".join(spec.command),
            cwd=str(cwd),
            status=status,
            exit_code=exit_code,
            stdout=stdout or "",
            stderr=stderr or "",
            duration_ms=int((time.monotonic() - started) * 1000),
            log_path=str(log_path),
        )
        _write_agent_log(
            log_path,
            command=spec.command,
            cwd=cwd,
            status=result.status,
            exit_code=result.exit_code,
            stdout=result.stdout,
            stderr=result.stderr,
        )
        return result


    def _run_windows_dsh(
        self,
        spec: AgentRunSpec,
        *,
        cwd: Path,
        log_path: Path,
        cancel_event=None,
    ) -> CommandResult:
        started = time.monotonic()
        windows_cwd = wsl_to_win(str(cwd))
        if not windows_cwd or len(windows_cwd) < 3 or windows_cwd[1] != ":":
            result = CommandResult(
                runtime="windows-dsh",
                command=" ".join(spec.command),
                cwd=str(cwd),
                status="failed",
                exit_code=None,
                stdout="",
                stderr=f"dsh requires a Windows drive cwd, got {cwd}",
                duration_ms=0,
                log_path=str(log_path),
            )
            _write_agent_log(
                log_path,
                command=spec.command,
                cwd=cwd,
                status=result.status,
                exit_code=result.exit_code,
                stdout=result.stdout,
                stderr=result.stderr,
            )
            return result

        credentials_path = _dsh_credentials_path()
        refs = _dsh_refs(credentials_path) if credentials_path else {}
        missing = [name for name in spec.env_from_dsh if not refs.get(name)]
        if missing:
            result = CommandResult(
                runtime="windows-dsh",
                command=" ".join(spec.command),
                cwd=str(cwd),
                status="failed",
                exit_code=None,
                stdout="",
                stderr="missing dsh credentials: " + ", ".join(missing),
                duration_ms=0,
                log_path=str(log_path),
            )
            _write_agent_log(
                log_path,
                command=spec.command,
                cwd=cwd,
                status=result.status,
                exit_code=result.exit_code,
                stdout=result.stdout,
                stderr=result.stderr,
            )
            return result

        args = [
            wsl_to_win(argument) if argument.startswith("/mnt/") else argument
            for argument in spec.command
        ]
        cmd_line = subprocess.list2cmdline(args)
        old_values = {name: os.environ.get(name) for name in spec.env_from_dsh}
        old_wslenv = os.environ.get("WSLENV")
        try:
            for name in spec.env_from_dsh:
                os.environ[name] = refs[name]
            parts = [part for part in (old_wslenv or "").split(":") if part]
            for name in spec.env_from_dsh:
                if name not in parts:
                    parts.append(name)
            os.environ["WSLENV"] = ":".join(parts)
            process = subprocess.Popen(
                ["/mnt/c/Windows/System32/cmd.exe", "/c", cmd_line],
                cwd=str(cwd),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                start_new_session=os.name == "posix",
            )
        finally:
            for name, value in old_values.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
            if old_wslenv is None:
                os.environ.pop("WSLENV", None)
            else:
                os.environ["WSLENV"] = old_wslenv

        status = "success"
        stdout = ""
        stderr = ""
        first = True
        while True:
            try:
                stdout, stderr = process.communicate(
                    input=spec.stdin if first else None, timeout=0.1
                )
                break
            except subprocess.TimeoutExpired:
                first = False
                if cancel_event is not None and cancel_event.is_set():
                    status = "cancelled"
                    _kill_process(process)
                    stdout, stderr = process.communicate()
                    break
                if time.monotonic() - started >= spec.timeout_sec:
                    status = "timeout"
                    _kill_process(process)
                    stdout, stderr = process.communicate()
                    break

        exit_code = process.returncode
        if status == "success" and exit_code != 0:
            status = "failed"
        result = CommandResult(
            runtime="windows-dsh",
            command=cmd_line,
            cwd=str(cwd),
            status=status,
            exit_code=exit_code,
            stdout=stdout or "",
            stderr=stderr or "",
            duration_ms=int((time.monotonic() - started) * 1000),
            log_path=str(log_path),
        )
        _write_agent_log(
            log_path,
            command=args,
            cwd=cwd,
            status=result.status,
            exit_code=result.exit_code,
            stdout=result.stdout,
            stderr=result.stderr,
        )
        return result


class AttemptRunner:
    def __init__(
        self,
        git_workspace: GitWorkspace,
        *,
        executor: AgentExecutor | None = None,
        test_runner: TestRunner | None = None,
        synthesize_manifest: bool = False,
    ) -> None:
        self.git_workspace = git_workspace
        self.executor = executor or SubprocessAgentExecutor()
        self.test_runner = test_runner or TestRunner()
        self.synthesize_manifest = synthesize_manifest

    def _synthesize_manifest(
        self, spec: AttemptSpec, worktree: Worktree, artifact_dir: Path
    ) -> ArtifactManifest | None:
        if spec.stage == "plan":
            plan_path = artifact_dir / "plan.md"
            if not plan_path.exists():
                return None
            return ArtifactManifest(
                run_id=spec.run_id,
                attempt_id=spec.attempt_id,
                stage="plan",
                base_commit=spec.base_commit,
                result_commit=None,
                artifacts={"plan.md": "plan.md"},
            )
        if spec.stage == "dev":
            if self.git_workspace.status(worktree):
                return None
            head = self.git_workspace.head(worktree)
            if head == spec.base_commit:
                return None
            diff_path = artifact_dir / "diff_summary.md"
            if not diff_path.exists():
                diff = self.git_workspace.diff(worktree)
                diff_path.write_text(
                    "# Diff summary\n\n```diff\n" + diff[:8000] + "\n```\n",
                    encoding="utf-8",
                )
            return ArtifactManifest(
                run_id=spec.run_id,
                attempt_id=spec.attempt_id,
                stage="dev",
                base_commit=spec.base_commit,
                result_commit=head,
                artifacts={"diff_summary.md": "diff_summary.md"},
            )
        return None

    def run(self, spec: AttemptSpec) -> AttemptResult:
        artifact_dir = Path(spec.artifact_dir)
        artifact_dir.mkdir(parents=True, exist_ok=True)
        worktree = self.git_workspace.prepare(spec.attempt_id, spec.base_commit)
        agent_result = self.executor.run(
            spec.agent,
            cwd=worktree.path,
            log_path=artifact_dir / "agent.log",
        )

        problems: list[str] = []
        if agent_result.status != "success":
            problems.append(
                f"agent {agent_result.status} (exit {agent_result.exit_code})"
            )

        manifest: ArtifactManifest | None = None
        manifest_path = artifact_dir / "manifest.json"
        if not manifest_path.exists() and self.synthesize_manifest:
            manifest = self._synthesize_manifest(spec, worktree, artifact_dir)
            if manifest is not None:
                manifest.write(manifest_path)
        if not manifest_path.exists() and self.synthesize_manifest:
            manifest = self._synthesize_manifest(spec, worktree, artifact_dir)
            if manifest is not None:
                manifest.write(manifest_path)
        if not manifest_path.exists():
            problems.append("missing manifest.json")
        else:
            try:
                manifest = ArtifactManifest.read(manifest_path)
            except ManifestError as exc:
                if self.synthesize_manifest:
                    manifest = self._synthesize_manifest(spec, worktree, artifact_dir)
                    if manifest is not None:
                        manifest.write(manifest_path)
                    else:
                        problems.append(str(exc))
                else:
                    problems.append(str(exc))
            if manifest is not None:
                problems.extend(
                    validate_artifacts(manifest, artifact_dir, spec.required_artifacts)
                )
                if spec.stage == "dev":
                    if not manifest.result_commit:
                        problems.append("missing result_commit")
                    elif not self.git_workspace.has_commit_in(
                        worktree, manifest.result_commit
                    ):
                        problems.append(
                            f"invalid result_commit: {manifest.result_commit}"
                        )

        status = self.git_workspace.status(worktree)
        if status:
            problems.append("dirty worktree: " + status.replace("\n", "; "))

        result_commit = self.git_workspace.head(worktree)
        if not status and spec.stage == "dev":
            try:
                result_commit = self.git_workspace.accept(worktree)
            except WorkspaceError as exc:
                problems.append(str(exc))
            else:
                if manifest and manifest.result_commit != result_commit:
                    problems.append(
                        "manifest result_commit does not match accepted commit"
                    )

        test_report: TestReport | None = None
        if spec.test_plan is not None and not problems:
            test_report = self.test_runner.run(
                spec.test_plan,
                workspace_root=worktree.path,
                toolchain=spec.test_toolchain,
                artifacts_dir=artifact_dir / "tests",
            )
            if not test_report.passed:
                problems.append(f"tests failed: {test_report.reason}")

        return AttemptResult(
            run_id=spec.run_id,
            attempt_id=spec.attempt_id,
            stage=spec.stage,
            accepted=not problems,
            reason="ok" if not problems else "; ".join(problems),
            worktree_path=str(worktree.path),
            base_commit=spec.base_commit,
            result_commit=result_commit,
            agent_status=agent_result.status,
            agent_exit_code=agent_result.exit_code,
            manifest=manifest,
            test_report=test_report,
        )
