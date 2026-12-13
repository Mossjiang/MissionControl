from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

import yaml

from app.execution.git_workspace import GitWorkspace, Worktree, WorkspaceError
from app.execution.manifest import (
    ArtifactManifest,
    ManifestError,
    validate_artifacts,
)
from app.execution.paths import wsl_to_win
from app.execution.runtime import CommandResult
from app.execution.stream import StreamCounter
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
    max_turns: int | None = None
    max_tool_calls: int | None = None
    windows_git_shim: bool = False
    resume_session_id: str | None = None
    on_started: Callable[[int], None] | None = None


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
    initial_patch: str | None = None
    resume_worktree: str | None = None
    resume_worktree_branch: str | None = None
    prior_cumulative_cost_usd: float | None = None
    cost_is_session_cumulative: bool = False
    cancel_event: threading.Event | None = None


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
    turns: int = 0
    tool_calls: int = 0
    cost_usd: float | None = None
    input_tokens: int = 0
    cache_read_input_tokens: int = 0
    output_tokens: int = 0
    duration_ms: int = 0
    tool_names: dict[str, int] = field(default_factory=dict)
    terminal_reason: str | None = None
    cap_hit: str | None = None
    failure_class: str | None = None
    failure_artifacts: tuple[str, ...] = ()
    limit_kind: str | None = None
    session_id: str | None = None
    resumable: bool = False
    limit_summary_ref: str | None = None
    cumulative_cost_usd: float | None = None
    worktree_branch: str | None = None
    cancelled: bool = False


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


def _terminate_process(process: subprocess.Popen[str], *, timeout_sec: int = 5) -> None:
    """Ask the agent to stop before forcing it.

    Claude Code persists its transcript continuously, but SIGTERM gives the
    in-flight turn a better chance to flush than SIGKILL.  A resumed session is
    only useful if the transcript contains the prior work.
    """
    try:
        if os.name == "posix":
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
        else:
            process.terminate()
    except (OSError, ProcessLookupError):
        try:
            process.terminate()
        except OSError:
            pass
    try:
        process.wait(timeout=timeout_sec)
    except subprocess.TimeoutExpired:
        _kill_process(process)


def _notify_started(spec: AgentRunSpec, pid: int) -> None:
    callback = spec.on_started
    if callback is None:
        return
    try:
        callback(pid)
    except Exception:
        # Process identity telemetry must never break the agent run.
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
        return self._run_streaming(
            spec, cwd=cwd, log_path=log_path, cancel_event=cancel_event
        )

    def _run_streaming(
        self,
        spec: AgentRunSpec,
        *,
        cwd: Path,
        log_path: Path,
        cancel_event=None,
    ) -> CommandResult:
        """Run a POSIX agent while counting stream events live.

        Claude Code emits one JSON object per line.  Reading stdout
        incrementally lets the executor stop at ``max_tool_calls``/``max_turns``
        instead of waiting for the USD budget to run out.
        """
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

        _notify_started(spec, process.pid)
        counter = StreamCounter(
            max_turns=spec.max_turns, max_tool_calls=spec.max_tool_calls
        )
        stdout_chunks: list[str] = []
        stderr_chunks: list[str] = []
        cap_event = threading.Event()

        def _read_stdout() -> None:
            try:
                if process.stdout is not None:
                    for line in process.stdout:
                        stdout_chunks.append(line)
                        if counter.feed_line(line):
                            cap_event.set()
                            break
            except (OSError, ValueError):
                pass
            finally:
                try:
                    if process.stdout is not None:
                        process.stdout.close()
                except OSError:
                    pass

        def _read_stderr() -> None:
            try:
                if process.stderr is not None:
                    for line in process.stderr:
                        stderr_chunks.append(line)
            except (OSError, ValueError):
                pass
            finally:
                try:
                    if process.stderr is not None:
                        process.stderr.close()
                except OSError:
                    pass

        try:
            if process.stdin is not None:
                if spec.stdin:
                    process.stdin.write(spec.stdin)
                process.stdin.close()
        except (BrokenPipeError, OSError):
            pass

        stdout_reader = threading.Thread(
            target=_read_stdout, name="agent-stdout", daemon=True
        )
        stderr_reader = threading.Thread(
            target=_read_stderr, name="agent-stderr", daemon=True
        )
        stdout_reader.start()
        stderr_reader.start()

        status = "success"
        while True:
            if cap_event.wait(0.1):
                status = "tool_budget_exceeded"
                _terminate_process(process)
                break
            if process.poll() is not None:
                break
            if cancel_event is not None and cancel_event.is_set():
                status = "cancelled"
                _terminate_process(process)
                break
            if time.monotonic() - started >= spec.timeout_sec:
                status = "timeout"
                _kill_process(process)
                break

        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            _kill_process(process)
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        stdout_reader.join(timeout=2)
        stderr_reader.join(timeout=2)

        exit_code = process.returncode
        if status == "success" and exit_code != 0:
            status = "failed"
        if status == "success" and counter.exceeded:
            # The agent finished after crossing the cap; still report the cap.
            status = "tool_budget_exceeded"

        stats = counter.stats
        result = CommandResult(
            runtime="agent",
            command=" ".join(spec.command),
            cwd=str(cwd),
            status=status,
            exit_code=exit_code,
            stdout="".join(stdout_chunks),
            stderr="".join(stderr_chunks),
            duration_ms=int((time.monotonic() - started) * 1000),
            log_path=str(log_path),
            turns=stats.turns,
            tool_calls=stats.tool_calls,
            cap_hit=counter.exceeded,
            terminal_reason=stats.terminal_reason,
            cost_usd=stats.cost_usd,
            cumulative_cost_usd=stats.cost_usd,
            input_tokens=stats.input_tokens,
            cache_read_input_tokens=stats.cache_read_input_tokens,
            output_tokens=stats.output_tokens,
            tool_names=stats.tool_names,
            session_id=stats.session_id,
            last_agent_text=stats.last_agent_text,
            last_write_content=stats.last_write_content,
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

        _notify_started(spec, process.pid)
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
                    _terminate_process(process)
                    try:
                        stdout, stderr = process.communicate(timeout=5)
                    except subprocess.TimeoutExpired:
                        _kill_process(process)
                        try:
                            stdout, stderr = process.communicate(timeout=2)
                        except subprocess.TimeoutExpired:
                            stdout, stderr = "", ""
                    break
                if time.monotonic() - started >= spec.timeout_sec:
                    status = "timeout"
                    _kill_process(process)
                    stdout, stderr = process.communicate()
                    break

        exit_code = process.returncode
        if status == "success" and exit_code != 0:
            status = "failed"

        # dsh runs through cmd.exe, so the process tree cannot be stopped by
        # killing the intermediate process.  Count the NDJSON after completion
        # and still surface the cap as a distinct failure.
        counter = StreamCounter(
            max_turns=spec.max_turns, max_tool_calls=spec.max_tool_calls
        )
        for line in (stdout or "").splitlines():
            counter.feed_line(line)
        stats = counter.stats
        if status == "success" and counter.exceeded:
            status = "tool_budget_exceeded"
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
            turns=stats.turns,
            tool_calls=stats.tool_calls,
            cap_hit=counter.exceeded,
            terminal_reason=stats.terminal_reason,
            cost_usd=stats.cost_usd,
            cumulative_cost_usd=stats.cost_usd,
            input_tokens=stats.input_tokens,
            cache_read_input_tokens=stats.cache_read_input_tokens,
            output_tokens=stats.output_tokens,
            tool_names=stats.tool_names,
            session_id=stats.session_id,
            last_agent_text=stats.last_agent_text,
            last_write_content=stats.last_write_content,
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

    @staticmethod
    def _limit_kind(agent_result: CommandResult) -> str | None:
        if agent_result.status == "tool_budget_exceeded":
            return agent_result.cap_hit or "max_tool_calls"
        if agent_result.terminal_reason in (
            "budget_exhausted",
            "error_max_budget_usd",
        ):
            return "budget"
        return None

    def _classify_agent_failure(
        self, spec: AttemptSpec, agent_result: CommandResult
    ) -> tuple[str | None, str | None]:
        """Return (failure_class, reason) for limit-style terminations.

        These are not product-code failures: the attempt must stay
        distinguishable from a broken edit or a failing test so the limit gate
        can offer the right action.
        """
        limit_kind = self._limit_kind(agent_result)
        if limit_kind is None:
            return None, None
        usage = (
            f"{agent_result.tool_calls} tool calls, "
            f"{agent_result.turns} turns"
        )
        if limit_kind == "budget":
            cost = (
                f", cumulative_cost_usd={agent_result.cumulative_cost_usd}"
                if agent_result.cumulative_cost_usd is not None
                else ""
            )
            reason = (
                "limit_exceeded: budget reached "
                f"(terminal_reason={agent_result.terminal_reason}{cost})"
            )
            if spec.stage == "dev":
                return "dev_budget_exhausted", reason
            return "limit_exceeded", reason
        reason = f"limit_exceeded: {limit_kind} reached ({usage})"
        if spec.stage == "dev":
            return "dev_tool_budget_exceeded", reason
        return "limit_exceeded", reason

    def _capture_patch(self, worktree: Worktree) -> str:
        """Stage everything, then return the full diff against the base commit."""
        self.git_workspace.stage_all(worktree)
        return self.git_workspace.diff_staged(worktree)

    def _checkpoint_dev_worktree(
        self, spec: AttemptSpec, worktree: Worktree
    ) -> tuple[str, str | None, str | None]:
        """Preserve the diff and commit uncommitted work after a budget stop.

        The dev contract orders commit before optional verification.  When the
        harness has to stop the agent, it performs the missing checkpoint so
        the attempt ends clean and recoverable instead of dirty with no
        manifest.
        """
        patch = ""
        checkpoint_commit: str | None = None
        problem: str | None = None
        try:
            patch = self._capture_patch(worktree)
            status = self.git_workspace.status(worktree)
            if status:
                checkpoint_commit = self.git_workspace.commit(
                    worktree,
                    f"dev: checkpoint after budget stop ({spec.attempt_id})",
                )
            else:
                head = self.git_workspace.head(worktree)
                if head != worktree.base_commit:
                    checkpoint_commit = head
        except WorkspaceError as exc:
            problem = f"checkpoint commit failed: {exc}"
        return patch, checkpoint_commit, problem

    def _patch_failure(
        self,
        spec: AttemptSpec,
        artifact_dir: Path,
        worktree: Worktree,
        exc: WorkspaceError,
    ) -> AttemptResult:
        """Record an explicit patch-apply failure without running the agent."""
        reason = f"patch_apply_failed: {exc}"
        agent_result = CommandResult(
            runtime="patch",
            command="git apply",
            cwd=str(worktree.path),
            status="failed",
            exit_code=None,
            stdout="",
            stderr=str(exc),
            duration_ms=0,
        )
        artifacts = self._write_failure_artifacts(
            spec,
            artifact_dir,
            problems=[reason],
            agent_result=agent_result,
            patch_text=spec.initial_patch or "",
            checkpoint_commit=None,
            classes=["patch_apply_failed"],
        )
        return AttemptResult(
            run_id=spec.run_id,
            attempt_id=spec.attempt_id,
            stage=spec.stage,
            accepted=False,
            reason=reason,
            worktree_path=str(worktree.path),
            base_commit=spec.base_commit,
            result_commit=self.git_workspace.head(worktree),
            agent_status="failed",
            agent_exit_code=None,
            manifest=None,
            failure_class="patch_apply_failed",
            failure_artifacts=artifacts,
        )

    @staticmethod
    def _failure_classes(problems: list[str], cap_class: str | None) -> list[str]:
        classes: list[str] = []
        if cap_class:
            classes.append(cap_class)
        hints = (
            ("limit_exceeded", "limit_exceeded"),
            ("patch_apply_failed", "patch_apply_failed"),
            ("missing manifest", "missing_manifest"),
            ("missing artifact", "missing_artifact"),
            ("dirty worktree", "dirty_worktree"),
            ("tests failed", "tests_failed"),
            ("invalid result_commit", "invalid_result_commit"),
            ("result_commit does not match", "invalid_result_commit"),
            ("checkpoint commit failed", "checkpoint_failed"),
            ("agent failed", "agent_failed"),
            ("agent timeout", "agent_timeout"),
            ("agent cancelled", "agent_cancelled"),
        )
        for problem in problems:
            for needle, name in hints:
                if needle in problem and name not in classes:
                    classes.append(name)
        return classes

    def _write_failure_artifacts(
        self,
        spec: AttemptSpec,
        artifact_dir: Path,
        *,
        problems: list[str],
        agent_result: CommandResult,
        patch_text: str,
        checkpoint_commit: str | None,
        classes: list[str],
        attempt_cost_usd: float | None = None,
    ) -> tuple[str, ...]:
        reason = "; ".join(problems)
        files = sorted(
            {
                match.group(2)
                for match in re.finditer(
                    r"^diff --git a/(.+?) b/(.+?)$", patch_text, re.MULTILINE
                )
            }
        )
        summary = [
            f"# Failed {spec.stage} attempt {spec.attempt_id}",
            "",
            f"- Reason: {reason}",
            f"- Agent status: {agent_result.status} "
            f"(exit {agent_result.exit_code})",
            f"- Turns: {agent_result.turns}",
            f"- Tool calls: {agent_result.tool_calls}",
        ]
        if agent_result.cap_hit:
            summary.append(f"- Cap reached: {agent_result.cap_hit}")
        if attempt_cost_usd is not None:
            summary.append(f"- Attempt cost (USD): {attempt_cost_usd}")
        if agent_result.cumulative_cost_usd is not None:
            summary.append(
                f"- Session cumulative cost (USD): "
                f"{agent_result.cumulative_cost_usd}"
            )
        summary.append(
            f"- Tokens: input={agent_result.input_tokens}, "
            f"cache_read={agent_result.cache_read_input_tokens}, "
            f"output={agent_result.output_tokens}"
        )
        if checkpoint_commit:
            summary.append(f"- Checkpoint commit: {checkpoint_commit}")
        summary += ["", "## Files changed", ""]
        summary += [f"- {path}" for path in files] if files else ["(none)"]
        if patch_text:
            summary += [
                "",
                "## Diff (truncated)",
                "",
                "```diff",
                patch_text[:3000],
                "```",
            ]
        summary.append("")

        failure = {
            "stage": spec.stage,
            "attempt_id": spec.attempt_id,
            "base_commit": spec.base_commit,
            "reason": reason,
            "classes": classes,
            "agent_status": agent_result.status,
            "agent_exit_code": agent_result.exit_code,
            "turns": agent_result.turns,
            "tool_calls": agent_result.tool_calls,
            "cap_hit": agent_result.cap_hit,
            "limit_kind": self._limit_kind(agent_result),
            "session_id": agent_result.session_id,
            "terminal_reason": agent_result.terminal_reason,
            "cost_usd": (
                attempt_cost_usd
                if attempt_cost_usd is not None
                else agent_result.cost_usd
            ),
            "cumulative_cost_usd": agent_result.cumulative_cost_usd,
            "input_tokens": agent_result.input_tokens,
            "cache_read_input_tokens": agent_result.cache_read_input_tokens,
            "output_tokens": agent_result.output_tokens,
            "tool_names": agent_result.tool_names,
            "duration_ms": agent_result.duration_ms,
            "checkpoint_commit": checkpoint_commit,
        }
        (artifact_dir / "failed.patch").write_text(patch_text, encoding="utf-8")
        (artifact_dir / "failed_diff.md").write_text(
            "\n".join(summary), encoding="utf-8"
        )
        (artifact_dir / "failure.json").write_text(
            json.dumps(failure, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return ("failed.patch", "failed_diff.md", "failure.json")

    def _write_limit_summary(
        self,
        spec: AttemptSpec,
        artifact_dir: Path,
        *,
        limit_kind: str,
        agent_result: CommandResult,
        patch_text: str,
        attempt_cost_usd: float | None,
    ) -> str:
        files = sorted(
            {
                match.group(2)
                for match in re.finditer(
                    r"^diff --git a/(.+?) b/(.+?)$", patch_text, re.MULTILINE
                )
            }
        )
        summary = [
            f"# Limit summary: {spec.stage} attempt {spec.attempt_id}",
            "",
            f"- Limit: {limit_kind}",
            f"- Turns: {agent_result.turns}",
            f"- Tool calls: {agent_result.tool_calls}",
        ]
        if attempt_cost_usd is not None:
            summary.append(f"- Attempt cost (USD): {attempt_cost_usd}")
        if agent_result.cumulative_cost_usd is not None:
            summary.append(
                f"- Session cumulative cost (USD): {agent_result.cumulative_cost_usd}"
            )
        if agent_result.session_id:
            summary.append(f"- Agent session: {agent_result.session_id}")
        summary += ["", "## Files changed", ""]
        summary += [f"- {path}" for path in files] if files else ["(none)"]
        last_output = agent_result.last_write_content or agent_result.last_agent_text
        if last_output:
            summary += [
                "",
                "## Last agent output",
                "",
                last_output[:12_000],
            ]
        if patch_text:
            summary += [
                "",
                "## Diff (truncated)",
                "",
                "```diff",
                patch_text[:3000],
                "```",
            ]
        summary.append("")
        (artifact_dir / "limit_summary.md").write_text(
            "\n".join(summary), encoding="utf-8"
        )
        return f"artifacts/{spec.attempt_id}/limit_summary.md"

    def _attempt_cost(
        self, spec: AttemptSpec, agent_result: CommandResult
    ) -> float | None:
        total = (
            agent_result.cumulative_cost_usd
            if agent_result.cumulative_cost_usd is not None
            else agent_result.cost_usd
        )
        if (
            spec.agent.runtime == "wsl"
            and spec.cost_is_session_cumulative
            and spec.prior_cumulative_cost_usd is not None
            and total is not None
        ):
            return max(total - spec.prior_cumulative_cost_usd, 0.0)
        return agent_result.cost_usd if agent_result.cost_usd is not None else total

    def run(self, spec: AttemptSpec) -> AttemptResult:
        artifact_dir = Path(spec.artifact_dir)
        artifact_dir.mkdir(parents=True, exist_ok=True)
        if spec.resume_worktree:
            resume_path = Path(spec.resume_worktree)
            if not resume_path.exists():
                raise WorkspaceError(
                    f"resume workspace does not exist: {resume_path}"
                )
            worktree = Worktree(
                attempt_id=spec.attempt_id,
                path=resume_path,
                branch=spec.resume_worktree_branch
                or f"attempt-{spec.attempt_id}",
                base_commit=spec.base_commit,
            )
        else:
            worktree = self.git_workspace.prepare(
                spec.attempt_id, spec.base_commit
            )
        if spec.initial_patch is not None and not spec.resume_worktree:
            try:
                self.git_workspace.apply_patch(worktree, spec.initial_patch)
            except WorkspaceError as exc:
                return self._patch_failure(spec, artifact_dir, worktree, exc)
        if spec.cancel_event is not None and spec.cancel_event.is_set():
            agent_result = CommandResult(
                runtime="agent",
                command=" ".join(spec.agent.command),
                cwd=str(worktree.path),
                status="cancelled",
                exit_code=None,
                stdout="",
                stderr="cancelled before agent start",
                duration_ms=0,
                log_path=str(artifact_dir / "agent.log"),
            )
            _write_agent_log(
                artifact_dir / "agent.log",
                command=spec.agent.command,
                cwd=worktree.path,
                status="cancelled",
                exit_code=None,
                stdout="",
                stderr="cancelled before agent start",
            )
        else:
            agent_result = self.executor.run(
                spec.agent,
                cwd=worktree.path,
                log_path=artifact_dir / "agent.log",
                cancel_event=spec.cancel_event,
            )
        cancelled = agent_result.status == "cancelled" or (
            spec.cancel_event is not None and spec.cancel_event.is_set()
        )
        attempt_cost = self._attempt_cost(spec, agent_result)
        result_total = (
            agent_result.cumulative_cost_usd
            if agent_result.cumulative_cost_usd is not None
            else agent_result.cost_usd
        )
        if (
            not spec.cost_is_session_cumulative
            and spec.prior_cumulative_cost_usd is not None
            and result_total is not None
        ):
            cumulative_cost = spec.prior_cumulative_cost_usd + result_total
        else:
            cumulative_cost = result_total

        problems: list[str] = []
        if cancelled:
            limit_kind = None
            cap_class, cap_reason = None, None
            problems.append("agent cancelled")
        else:
            limit_kind = self._limit_kind(agent_result)
            cap_class, cap_reason = self._classify_agent_failure(spec, agent_result)
            if cap_reason:
                problems.append(cap_reason)
            elif agent_result.status != "success":
                problems.append(
                    f"agent {agent_result.status} (exit {agent_result.exit_code})"
                )
        if (
            not cancelled
            and spec.cancel_event is not None
            and spec.cancel_event.is_set()
        ):
            # A stop can arrive while the harness is validating the agent
            # result.  It must win before any dev commit is accepted.
            cancelled = True
            limit_kind = None
            cap_class = None
            problems.append("agent cancelled")

        patch_text = ""
        checkpoint_commit: str | None = None
        if cap_class and spec.stage == "dev":
            patch_text, checkpoint_commit, checkpoint_problem = (
                self._checkpoint_dev_worktree(spec, worktree)
            )
            if checkpoint_problem:
                problems.append(checkpoint_problem)

        manifest: ArtifactManifest | None = None
        manifest_path = artifact_dir / "manifest.json"
        if not cancelled:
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
                        manifest = self._synthesize_manifest(
                            spec, worktree, artifact_dir
                        )
                        if manifest is not None:
                            manifest.write(manifest_path)
                        else:
                            problems.append(str(exc))
                    else:
                        problems.append(str(exc))
                if manifest is not None:
                    problems.extend(
                        validate_artifacts(
                            manifest, artifact_dir, spec.required_artifacts
                        )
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
        if not cancelled and not status and spec.stage == "dev":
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

        failure_artifacts: tuple[str, ...] = ()
        failure_classes = self._failure_classes(problems, cap_class)
        if problems:
            if not patch_text:
                try:
                    patch_text = self._capture_patch(worktree)
                except WorkspaceError:
                    patch_text = ""
            failure_artifacts = self._write_failure_artifacts(
                spec,
                artifact_dir,
                problems=problems,
                agent_result=agent_result,
                patch_text=patch_text,
                checkpoint_commit=checkpoint_commit,
                classes=failure_classes,
                attempt_cost_usd=attempt_cost,
            )

        limit_summary_ref: str | None = None
        if limit_kind:
            if not patch_text:
                try:
                    patch_text = self._capture_patch(worktree)
                except WorkspaceError:
                    patch_text = ""
            limit_summary_ref = self._write_limit_summary(
                spec,
                artifact_dir,
                limit_kind=limit_kind,
                agent_result=agent_result,
                patch_text=patch_text,
                attempt_cost_usd=attempt_cost,
            )
            failure_artifacts = (*failure_artifacts, "limit_summary.md")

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
            turns=agent_result.turns,
            tool_calls=agent_result.tool_calls,
            cost_usd=attempt_cost,
            cumulative_cost_usd=cumulative_cost,
            input_tokens=agent_result.input_tokens,
            cache_read_input_tokens=agent_result.cache_read_input_tokens,
            output_tokens=agent_result.output_tokens,
            duration_ms=agent_result.duration_ms,
            tool_names=agent_result.tool_names,
            terminal_reason=agent_result.terminal_reason,
            cap_hit=agent_result.cap_hit,
            failure_class=failure_classes[0] if failure_classes else None,
            failure_artifacts=failure_artifacts,
            limit_kind=limit_kind,
            session_id=agent_result.session_id,
            resumable=bool(
                agent_result.session_id and Path(worktree.path).exists()
            ),
            limit_summary_ref=limit_summary_ref,
            worktree_branch=worktree.branch,
            cancelled=cancelled,
        )
