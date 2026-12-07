import shutil
import threading
import time
import uuid
from pathlib import Path

import pytest

from app.execution.runtime import (
    WindowsRuntime,
    WslRuntime,
    build_windows_command,
    build_wsl_command,
    win_to_wsl,
    wsl_to_win,
)

HAS_CMD = shutil.which("cmd.exe") is not None
HAS_PWSH = shutil.which("pwsh.exe") is not None


def test_wsl_runtime_runs_command_in_cwd(tmp_path: Path) -> None:
    result = WslRuntime().run("pwd", cwd=str(tmp_path))

    assert result.status == "success"
    assert result.exit_code == 0
    assert str(tmp_path) in result.stdout


def test_wsl_runtime_reports_nonzero_exit(tmp_path: Path) -> None:
    result = WslRuntime().run("echo boom >&2; exit 3", cwd=str(tmp_path))

    assert result.status == "failed"
    assert result.exit_code == 3
    assert "boom" in result.stderr


def test_wsl_runtime_times_out(tmp_path: Path) -> None:
    started = time.monotonic()
    result = WslRuntime().run("sleep 2", cwd=str(tmp_path), timeout_sec=0.2)

    assert result.status == "timeout"
    assert time.monotonic() - started < 1.8


def test_wsl_runtime_can_be_cancelled(tmp_path: Path) -> None:
    cancel = threading.Event()
    timer = threading.Timer(0.2, cancel.set)
    timer.start()
    try:
        result = WslRuntime().run(
            "sleep 2", cwd=str(tmp_path), timeout_sec=10, cancel_event=cancel
        )
    finally:
        timer.cancel()

    assert result.status == "cancelled"


def test_log_contains_output_but_not_env_secrets(tmp_path: Path) -> None:
    log_path = tmp_path / "run.log"

    result = WslRuntime().run(
        "echo visible",
        cwd=str(tmp_path),
        env={"SECRET_TOKEN": "do-not-log"},
        log_path=log_path,
    )

    assert result.status == "success"
    text = log_path.read_text(encoding="utf-8")
    assert "visible" in text
    assert "do-not-log" not in text


@pytest.mark.skipif(not HAS_CMD, reason="cmd.exe is not available")
def test_windows_runtime_runs_echo() -> None:
    result = WindowsRuntime().run("echo hello")

    assert result.status == "success"
    assert "hello" in result.stdout


@pytest.mark.skipif(not HAS_PWSH, reason="pwsh.exe is not available")
def test_windows_runtime_sets_cwd_with_pwsh() -> None:
    workdir = Path("/mnt/c/Windows/Temp") / f"mc-runtime-{uuid.uuid4().hex}"
    workdir.mkdir()
    try:
        result = WindowsRuntime().run("(Get-Location).Path", cwd=str(workdir))
    finally:
        workdir.rmdir()

    assert result.status == "success"
    assert wsl_to_win(str(workdir)) in result.stdout


def test_windows_command_prefixes_toolchain_and_cwd_with_pwsh() -> None:
    command = build_windows_command(
        "msbuild x.sln",
        cwd="/mnt/d/workdir/demo-project",
        toolchain={"msbuild": r"C:\tools\MSBuild\Current\Bin\MSBuild.exe"},
    )

    assert "Set-Location -LiteralPath 'D:\\workdir\\demo-project'" in command
    assert "$env:PATH = 'C:\\tools\\MSBuild\\Current\\Bin;' + $env:PATH" in command
    assert "msbuild x.sln" in command
    assert "exit $LASTEXITCODE" in command
    assert "[Console]::OutputEncoding" in command


def test_windows_command_cmd_fallback() -> None:
    command = build_windows_command(
        "msbuild x.sln",
        cwd="/mnt/d/workdir/demo-project",
        toolchain={"msbuild": r"C:\tools\MSBuild\Current\Bin\MSBuild.exe"},
        shell="cmd",
    )

    assert 'set "PATH=C:\\tools\\MSBuild\\Current\\Bin;%PATH%"' in command
    assert 'cd /d "D:\\workdir\\demo-project"' in command
    assert command.endswith("msbuild x.sln")


def test_wsl_command_prefixes_toolchain() -> None:
    command = build_wsl_command(
        "pnpm typecheck",
        toolchain={"pnpm": "/usr/local/bin/pnpm"},
    )

    assert command.startswith('export PATH="/usr/local/bin:$PATH";')
    assert command.endswith("pnpm typecheck")


def test_path_mapping_round_trip() -> None:
    assert wsl_to_win("/mnt/d/workdir/demo-project") == r"D:\workdir\demo-project"
    assert win_to_wsl(r"D:\workdir\demo-project") == "/mnt/d/workdir/demo-project"
    assert win_to_wsl(r"E:\tools\Java\jdk1.8.0_11") == "/mnt/e/tools/Java/jdk1.8.0_11"
