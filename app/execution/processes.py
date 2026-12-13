from __future__ import annotations

import os
import signal
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ProcessIdentity:
    """Stable identity for a process we recorded ourselves.

    ``start_ticks`` is the kernel start time from /proc/<pid>/stat.  Comparing
    it before signalling avoids killing an unrelated process that reused the
    same PID after a restart.
    """

    pid: int
    pgid: int | None
    start_ticks: int | None


def _stat_fields(pid: int) -> list[str] | None:
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        _head, tail = raw.rsplit(")", 1)
    except ValueError:
        return None
    return tail.split()


def read_process_identity(pid: int) -> ProcessIdentity | None:
    """Read PID, process group, and start time from procfs.

    Returns ``None`` when procfs is unavailable (for example on a native
    Windows backend) or the process is already gone.
    """

    if pid <= 0:
        return None
    fields = _stat_fields(pid)
    # fields[0] is state (stat field 3); starttime is stat field 22.
    if fields is None or len(fields) < 20:
        return None
    try:
        pgid = int(fields[2])
        start_ticks = int(fields[19])
    except (IndexError, ValueError):
        return None
    return ProcessIdentity(pid=pid, pgid=pgid, start_ticks=start_ticks)


def _cmdline(pid: int) -> str:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return ""
    return raw.replace(b"\x00", b" ").decode("utf-8", "replace")


def _cwd(pid: int) -> str:
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        return ""


def _matches(identity: ProcessIdentity, markers: list[str]) -> bool:
    if identity.start_ticks is None:
        return False
    current = read_process_identity(identity.pid)
    if current is None or current.start_ticks != identity.start_ticks:
        return False
    wanted = [marker for marker in markers if marker]
    if not wanted:
        return False
    haystack = f"{_cmdline(identity.pid)}\n{_cwd(identity.pid)}"
    return any(marker in haystack for marker in wanted)


def _alive(pid: int) -> bool:
    fields = _stat_fields(pid)
    if fields is None:
        return False
    return fields[0] not in ("Z", "X")


def _signal(identity: ProcessIdentity, sig: int) -> None:
    try:
        if identity.pgid and identity.pgid > 0:
            os.killpg(identity.pgid, sig)
        else:
            os.kill(identity.pid, sig)
    except (OSError, ProcessLookupError):
        pass


def terminate_verified(
    identity: ProcessIdentity,
    markers: list[str],
    *,
    timeout_sec: float = 5.0,
) -> bool:
    """Terminate a recorded process only after re-verifying its identity.

    The marker check is deliberately strict: the PID must still have the same
    kernel start time and its command line or working directory must contain a
    run/attempt marker.  This prevents a stale PID from killing an unrelated
    process after a restart.
    """

    if not _matches(identity, markers):
        return False
    _signal(identity, signal.SIGTERM)
    deadline = time.monotonic() + max(timeout_sec, 0.0)
    while time.monotonic() < deadline:
        if not _alive(identity.pid):
            return True
        time.sleep(0.1)
    _signal(identity, signal.SIGKILL)
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if not _alive(identity.pid):
            return True
        time.sleep(0.1)
    return not _alive(identity.pid)
