from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from app.execution.filesync import sync_tree
from app.execution.git_workspace import WorkspaceError


@dataclass(frozen=True)
class RepoUnit:
    name: str
    path: str
    source_path: Path
    excludes: tuple[str, ...] = ()


@dataclass(frozen=True)
class UnitWorktree:
    name: str
    path: Path
    base_commit: str


@dataclass(frozen=True)
class CompositeWorktree:
    attempt_id: str
    root: Path
    units: dict[str, UnitWorktree]


@dataclass(frozen=True)
class UnitState:
    name: str
    path: str
    base_commit: str
    result_commit: str | None
    changed: bool
    dirty: bool


@dataclass(frozen=True)
class MultiRepoManifest:
    run_id: str
    attempt_id: str
    stage: str
    units: dict[str, UnitState]
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def write(self, path: str | Path) -> Path:
        manifest_path = Path(path)
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(
            json.dumps(asdict(self), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return manifest_path


class MultiRepoWorkspace:
    def __init__(
        self,
        units: list[RepoUnit],
        workspace_root: str | Path,
        excludes: list[str] | None = None,
    ) -> None:
        self.units = {unit.name: unit for unit in units}
        if len(self.units) != len(units):
            raise WorkspaceError("unit names must be unique")
        self.workspace_root = Path(workspace_root).resolve()
        self.excludes = list(excludes or [])
        seen_paths: set[str] = set()
        for unit in units:
            path = Path(unit.path)
            if path.is_absolute() or ".." in path.parts:
                raise WorkspaceError(
                    f"unit path must be relative and stay inside workspace: {unit.path}"
                )
            if unit.path in seen_paths:
                raise WorkspaceError(f"unit paths must be unique: {unit.path}")
            seen_paths.add(unit.path)

    def _git(self, args: list[str], *, cwd: Path, check: bool = True) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if check and result.returncode != 0:
            raise WorkspaceError(
                f"git {' '.join(args)} failed in {cwd}: "
                f"{(result.stderr or result.stdout).strip()}"
            )
        return result.stdout.strip()

    def prepare(
        self, attempt_id: str, baseline_root: str | Path | None = None
    ) -> CompositeWorktree:
        root = self.workspace_root / attempt_id
        if root.exists():
            raise WorkspaceError(f"workspace already exists: {root}")
        baseline = Path(baseline_root).resolve() if baseline_root else None
        units: dict[str, UnitWorktree] = {}
        try:
            for unit in self.units.values():
                source = (baseline / unit.path) if baseline else unit.source_path
                destination = root / unit.path
                sync_tree(
                    source,
                    destination,
                    [*self.excludes, *unit.excludes],
                )
                base_commit = self._git(["rev-parse", "HEAD"], cwd=destination)
                units[unit.name] = UnitWorktree(
                    name=unit.name,
                    path=destination,
                    base_commit=base_commit,
                )
        except Exception:
            shutil.rmtree(root, ignore_errors=True)
            raise
        return CompositeWorktree(attempt_id=attempt_id, root=root, units=units)

    def status(self, unit: UnitWorktree) -> str:
        return self._git(["status", "--porcelain"], cwd=unit.path)

    def is_clean(self, unit: UnitWorktree) -> bool:
        return not self.status(unit)

    def commit(self, unit: UnitWorktree, message: str) -> str:
        if not self.status(unit):
            raise WorkspaceError(f"{unit.name}: no changes to commit")
        self._git(["add", "-A"], cwd=unit.path)
        self._git(["commit", "--no-verify", "-m", message], cwd=unit.path)
        return self._git(["rev-parse", "HEAD"], cwd=unit.path)

    def accept(self, unit: UnitWorktree) -> str:
        status = self.status(unit)
        if status:
            raise WorkspaceError(
                f"{unit.name}: dirty worktree: " + status.replace("\n", "; ")
            )
        head = self._git(["rev-parse", "HEAD"], cwd=unit.path)
        if head == unit.base_commit:
            raise WorkspaceError(f"{unit.name}: no changes accepted")
        return head

    def diff(self, unit: UnitWorktree) -> str:
        return self._git(["diff", unit.base_commit, "--"], cwd=unit.path)

    def changed_units(self, worktree: CompositeWorktree) -> list[str]:
        changed: list[str] = []
        for name, unit in worktree.units.items():
            head = self._git(["rev-parse", "HEAD"], cwd=unit.path)
            if head != unit.base_commit or self.status(unit):
                changed.append(name)
        return changed

    def manifest(
        self, worktree: CompositeWorktree, *, run_id: str, stage: str
    ) -> MultiRepoManifest:
        states: dict[str, UnitState] = {}
        for name, unit in worktree.units.items():
            head = self._git(["rev-parse", "HEAD"], cwd=unit.path)
            dirty = bool(self.status(unit))
            changed = head != unit.base_commit or dirty
            states[name] = UnitState(
                name=name,
                path=str(unit.path),
                base_commit=unit.base_commit,
                result_commit=head if changed else None,
                changed=changed,
                dirty=dirty,
            )
        return MultiRepoManifest(
            run_id=run_id,
            attempt_id=worktree.attempt_id,
            stage=stage,
            units=states,
        )

    def cleanup(self, worktree: CompositeWorktree) -> None:
        shutil.rmtree(worktree.root, ignore_errors=True)
        if worktree.root.exists():
            raise WorkspaceError(f"failed to remove workspace: {worktree.root}")
