from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from app.execution.paths import is_windows_path, toolchain_dirs, win_to_wsl, wsl_to_win

CommandStatus = Literal[
    "success",
    "failed",
    "timeout",
    "cancelled",
    "tool_budget_exceeded",
]


@dataclass(frozen=True)
class CommandResult:
    runtime: str
    command: str
    cwd: str | None
    status: CommandStatus
    exit_code: int | None
    stdout: str
    stderr: str
    duration_ms: int
    log_path: str | None = None
    turns: int = 0
    tool_calls: int = 0
    cap_hit: str | None = None
    terminal_reason: str | None = None
    cost_usd: float | None = None
    input_tokens: int = 0
    cache_read_input_tokens: int = 0
    output_tokens: int = 0
    tool_names: dict[str, int] = field(default_factory=dict)
    session_id: str | None = None
    cumulative_cost_usd: float | None = None
    last_agent_text: str | None = None
    last_write_content: str | None = None


def _pwsh_quote(value: str) -> str:
    return value.replace("'", "''")


def _build_cmd_command(
    command: str,
    cwd: str | None,
    toolchain: dict[str, str] | None,
) -> str:
    prefix: list[str] = ["chcp 65001 >nul"]
    directories = toolchain_dirs(toolchain)
    if directories:
        prefix.append(f'set "PATH={";".join(directories)};%PATH%"')
    if cwd:
        windows_cwd = wsl_to_win(cwd)
        if not is_windows_path(windows_cwd):
            raise RuntimeError(
                f"Windows runtime requires a drive-letter cwd, got {cwd!r}"
            )
        prefix.append(f'cd /d "{windows_cwd}"')
    return " && ".join([*prefix, command])


def build_windows_command(
    command: str,
    cwd: str | None = None,
    toolchain: dict[str, str] | None = None,
    shell: Literal["pwsh", "cmd"] = "pwsh",
) -> str:
    if shell == "cmd":
        return _build_cmd_command(command, cwd, toolchain)
    if shell != "pwsh":
        raise ValueError(f"unknown Windows shell: {shell}")

    lines = [
        "chcp.com 65001 > $null",
        "$ErrorActionPreference = 'Stop'",
        "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()",
    ]
    directories = toolchain_dirs(toolchain)
    if directories:
        joined = ";".join(directories)
        lines.append(f"$env:PATH = '{_pwsh_quote(joined)};' + $env:PATH")
    if cwd:
        windows_cwd = wsl_to_win(cwd)
        if not is_windows_path(windows_cwd):
            raise RuntimeError(
                f"Windows runtime requires a drive-letter cwd, got {cwd!r}"
            )
        lines.append(f"Set-Location -LiteralPath '{_pwsh_quote(windows_cwd)}'")
    lines.extend([command, "exit $LASTEXITCODE"])
    return "\n".join(lines)


def build_wsl_command(
    command: str,
    toolchain: dict[str, str] | None = None,
) -> str:
    directories = toolchain_dirs(toolchain)
    if not directories:
        return command
    return f'export PATH="{":".join(directories)}:$PATH"; {command}'


def _kill_process(process: subprocess.Popen[str], windows: bool) -> None:
    if windows:
        try:
            subprocess.run(
                ["taskkill.exe", "/T", "/F", "/PID", str(process.pid)],
                capture_output=True,
                check=False,
            )
        except OSError:
            pass
    elif os.name == "posix":
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
            return
        except (OSError, ProcessLookupError):
            pass
    try:
        process.kill()
    except OSError:
        pass


def _write_log(
    log_path: Path | None,
    *,
    runtime_name: str,
    command: str,
    cwd: str | None,
    status: str,
    exit_code: int | None,
    stdout: str,
    stderr: str,
) -> None:
    if log_path is None:
        return
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(
            "\n".join(
                [
                    f"$ [{runtime_name}] {command}",
                    f"cwd: {cwd or ''}",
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
        # Logging must never turn a successful command into a failure.
        pass


def _windows_process_cwd() -> str | None:
    for candidate in ("/mnt/c/Windows/Temp", "/mnt/c"):
        if os.path.isdir(candidate):
            return candidate
    return None


def _execute(
    args: list[str],
    *,
    runtime_name: str,
    command: str,
    cwd: str | None,
    process_cwd: str | None,
    timeout_sec: float,
    env: dict[str, str] | None,
    cancel_event,
    log_path: Path | None,
    kill_windows: bool,
) -> CommandResult:
    started = time.monotonic()
    merged_env = None if env is None else {**os.environ, **env}
    try:
        process = subprocess.Popen(
            args,
            cwd=process_cwd,
            env=merged_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            start_new_session=os.name == "posix",
        )
    except FileNotFoundError as exc:
        result = CommandResult(
            runtime=runtime_name,
            command=command,
            cwd=cwd,
            status="failed",
            exit_code=None,
            stdout="",
            stderr=str(exc),
            duration_ms=int((time.monotonic() - started) * 1000),
            log_path=str(log_path) if log_path else None,
        )
        _write_log(
            log_path,
            runtime_name=runtime_name,
            command=command,
            cwd=cwd,
            status=result.status,
            exit_code=result.exit_code,
            stdout=result.stdout,
            stderr=result.stderr,
        )
        return result

    status: CommandStatus = "success"
    stdout = ""
    stderr = ""
    while True:
        try:
            stdout, stderr = process.communicate(timeout=0.1)
            break
        except subprocess.TimeoutExpired:
            if cancel_event is not None and cancel_event.is_set():
                status = "cancelled"
                _kill_process(process, windows=kill_windows)
                stdout, stderr = process.communicate()
                break
            if time.monotonic() - started >= timeout_sec:
                status = "timeout"
                _kill_process(process, windows=kill_windows)
                stdout, stderr = process.communicate()
                break

    exit_code = process.returncode
    if status == "success" and exit_code != 0:
        status = "failed"

    result = CommandResult(
        runtime=runtime_name,
        command=command,
        cwd=cwd,
        status=status,
        exit_code=exit_code,
        stdout=stdout or "",
        stderr=stderr or "",
        duration_ms=int((time.monotonic() - started) * 1000),
        log_path=str(log_path) if log_path else None,
    )
    _write_log(
        log_path,
        runtime_name=runtime_name,
        command=command,
        cwd=cwd,
        status=result.status,
        exit_code=result.exit_code,
        stdout=result.stdout,
        stderr=result.stderr,
    )
    return result


class WindowsRuntime:
    name = "windows"

    def __init__(
        self,
        toolchain: dict[str, str] | None = None,
        shell: Literal["pwsh", "cmd"] = "pwsh",
    ) -> None:
        self.toolchain = toolchain or {}
        self.shell = shell
        if shell == "pwsh" and shutil.which("pwsh.exe") is None:
            self.shell = "cmd"

    def run(
        self,
        command: str,
        *,
        cwd: str | None = None,
        timeout_sec: float = 600,
        env: dict[str, str] | None = None,
        cancel_event=None,
        log_path: Path | None = None,
    ) -> CommandResult:
        full_command = build_windows_command(
            command, cwd=cwd, toolchain=self.toolchain, shell=self.shell
        )
        if self.shell == "pwsh":
            args = [
                "pwsh.exe",
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                full_command,
            ]
        else:
            args = ["cmd.exe", "/d", "/c", full_command]
        return _execute(
            args,
            runtime_name=self.name,
            command=full_command,
            cwd=cwd,
            process_cwd=_windows_process_cwd(),
            timeout_sec=timeout_sec,
            env=env,
            cancel_event=cancel_event,
            log_path=log_path,
            kill_windows=True,
        )


class WslRuntime:
    name = "wsl"

    def __init__(self, toolchain: dict[str, str] | None = None) -> None:
        self.toolchain = toolchain or {}

    def run(
        self,
        command: str,
        *,
        cwd: str | None = None,
        timeout_sec: float = 600,
        env: dict[str, str] | None = None,
        cancel_event=None,
        log_path: Path | None = None,
    ) -> CommandResult:
        full_command = build_wsl_command(command, toolchain=self.toolchain)
        return _execute(
            ["bash", "-lc", full_command],
            runtime_name=self.name,
            command=full_command,
            cwd=cwd,
            process_cwd=str(cwd) if cwd else None,
            timeout_sec=timeout_sec,
            env=env,
            cancel_event=cancel_event,
            log_path=log_path,
            kill_windows=False,
        )


def runtime_for(
    name: str,
    toolchain: dict[str, str] | None = None,
    windows_shell: Literal["pwsh", "cmd"] = "pwsh",
):
    if name == "windows":
        return WindowsRuntime(toolchain, shell=windows_shell)
    if name == "wsl":
        return WslRuntime(toolchain)
    raise ValueError(f"unknown runtime: {name}")


__all__ = [
    "CommandResult",
    "WindowsRuntime",
    "WslRuntime",
    "build_windows_command",
    "build_wsl_command",
    "runtime_for",
    "win_to_wsl",
    "wsl_to_win",
]
