from __future__ import annotations

import fnmatch
import shutil
from pathlib import Path

from app.execution.git_workspace import WorkspaceError


def _is_excluded(relative: str, name: str, excludes: list[str]) -> bool:
    for pattern in excludes:
        pattern = pattern.strip()
        if not pattern:
            continue
        if pattern.startswith("**/"):
            pattern = pattern[3:]
        if pattern.startswith("/"):
            if fnmatch.fnmatch(relative, pattern[1:]):
                return True
        elif fnmatch.fnmatch(name, pattern) or fnmatch.fnmatch(relative, pattern):
            return True
    return False


def sync_tree(source: str | Path, destination: str | Path, excludes: list[str]) -> Path:
    source_path = Path(source).resolve()
    destination_path = Path(destination).resolve()
    if not source_path.is_dir():
        raise WorkspaceError(f"sync source is not a directory: {source_path}")
    if destination_path.exists():
        shutil.rmtree(destination_path)
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination_path.with_name(destination_path.name + ".tmp")
    if temporary.exists():
        shutil.rmtree(temporary)

    def ignore(directory: str, names: list[str]) -> set[str]:
        relative_dir = Path(directory).relative_to(source_path)
        ignored: set[str] = set()
        for name in names:
            relative = (relative_dir / name).as_posix()
            if _is_excluded(relative, name, excludes):
                ignored.add(name)
        return ignored

    try:
        shutil.copytree(
            source_path,
            temporary,
            ignore=ignore,
            symlinks=True,
        )
        temporary.rename(destination_path)
    except Exception:
        if temporary.exists():
            shutil.rmtree(temporary, ignore_errors=True)
        raise
    return destination_path
