from __future__ import annotations

import ntpath
import re
from pathlib import Path

_DRIVE_PATH = re.compile(r"^([A-Za-z]):[\\/](.*)$")
_WSL_MNT_PATH = re.compile(r"^/mnt/([A-Za-z])/(.*)$")


def wsl_to_win(path: str) -> str:
    """Map /mnt/<drive>/... to <Drive>:\\...; leave other paths unchanged."""
    match = _WSL_MNT_PATH.match(path)
    if not match:
        return path
    drive, rest = match.groups()
    return f"{drive.upper()}:\\" + rest.replace("/", "\\")


def win_to_wsl(path: str) -> str:
    """Map <Drive>:\\... to /mnt/<drive>/...; leave other paths unchanged."""
    match = _DRIVE_PATH.match(path)
    if not match:
        return path
    drive, rest = match.groups()
    return f"/mnt/{drive.lower()}/{rest.replace('\\', '/')}"


def is_windows_path(path: str) -> bool:
    return bool(_DRIVE_PATH.match(path))


def toolchain_dirs(toolchain: dict[str, str] | None) -> list[str]:
    """Return directories that should be prepended to PATH."""
    directories: list[str] = []
    for value in (toolchain or {}).values():
        if not value:
            continue
        if "\\" in value or _DRIVE_PATH.match(value):
            parent = ntpath.dirname(value)
        else:
            parsed = Path(value)
            parent = str(parsed.parent) if str(parsed.parent) not in ("", ".") else value
        directories.append(parent or value)
    return directories
