from __future__ import annotations

import os
import signal
import subprocess
import sys
from dataclasses import replace

import pytest

from app.execution.processes import read_process_identity, terminate_verified

pytestmark = pytest.mark.skipif(
    os.name != "posix" or not os.path.isdir("/proc"),
    reason="procfs process identity is POSIX-only",
)


def spawn(marker: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import time; time.sleep(60)",
            marker,
        ],
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def test_read_process_identity_round_trips() -> None:
    process = spawn("JMC_IDENTITY_MARKER")
    try:
        identity = read_process_identity(process.pid)
        assert identity is not None
        assert identity.pid == process.pid
        assert identity.pgid == process.pid
        assert identity.start_ticks is not None
        assert identity.start_ticks > 0
    finally:
        process.kill()
        process.wait(timeout=5)


def test_terminate_verified_kills_matching_process_group() -> None:
    process = spawn("JMC_STOP_MARKER")
    try:
        identity = read_process_identity(process.pid)
        assert identity is not None
        assert terminate_verified(
            identity, ["JMC_STOP_MARKER"], timeout_sec=2
        )
        assert process.wait(timeout=5) is not None
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)


def test_terminate_verified_refuses_wrong_marker_or_reused_pid() -> None:
    process = spawn("JMC_STOP_MARKER")
    try:
        identity = read_process_identity(process.pid)
        assert identity is not None
        assert not terminate_verified(identity, ["different-run"], timeout_sec=1)
        assert process.poll() is None

        assert not terminate_verified(
            replace(identity, start_ticks=(identity.start_ticks or 0) + 1),
            ["JMC_STOP_MARKER"],
            timeout_sec=1,
        )
        assert process.poll() is None
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)
