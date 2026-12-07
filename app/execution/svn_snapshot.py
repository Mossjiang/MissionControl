from __future__ import annotations

import fnmatch
import json
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from app.execution.git_workspace import GitWorkspace, Worktree, WorkspaceError


class SvnSnapshotWorkspace:
    """One-time source snapshot of an SVN working copy, then git worktrees."""

    def __init__(
        self,
        source: str | Path,
        baseline_repo: str | Path,
        workspace_root: str | Path,
        excludes: list[str] | None = None,
    ) -> None:
        self.source = Path(source).resolve()
        self.baseline_repo = Path(baseline_repo).resolve()
        self.workspace_root = Path(workspace_root).resolve()
        self.excludes = list(excludes or [])
        self.git_workspace = GitWorkspace(self.baseline_repo, self.workspace_root)

    def _git(self, args: list[str], *, cwd: Path | None = None) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd or self.baseline_repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if result.returncode != 0:
            raise WorkspaceError(
                f"git {' '.join(args)} failed: {(result.stderr or result.stdout).strip()}"
            )
        return result.stdout.strip()

    def _is_excluded(self, relative: str, name: str) -> bool:
        if name in (".git", ".svn"):
            return True
        for pattern in self.excludes:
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

    def _ignore(self, directory: str, names: list[str]) -> set[str]:
        directory_path = Path(directory)
        relative_dir = directory_path.relative_to(self.source)
        ignored: set[str] = set()
        for name in names:
            relative = (relative_dir / name).as_posix()
            if self._is_excluded(relative, name):
                ignored.add(name)
        return ignored

    def ensure_baseline(self) -> str:
        if not self.source.is_dir():
            raise WorkspaceError(f"SVN working copy not found: {self.source}")
        if (self.baseline_repo / ".git").is_dir():
            return self._git(["rev-parse", "HEAD"], cwd=self.baseline_repo)
        if self.baseline_repo.exists():
            raise WorkspaceError(
                f"baseline path exists but is not a git repo: {self.baseline_repo}"
            )

        temporary = self.baseline_repo.with_name(self.baseline_repo.name + ".tmp")
        if temporary.exists():
            shutil.rmtree(temporary)
        self.baseline_repo.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copytree(
                self.source,
                temporary,
                ignore=self._ignore,
                symlinks=True,
            )
            self._git(["init", "-b", "main"], cwd=temporary)
            self._git(["config", "user.email", "mission-control@local"], cwd=temporary)
            self._git(["config", "user.name", "Jira Mission Control"], cwd=temporary)
            self._git(["config", "commit.gpgsign", "false"], cwd=temporary)
            exclude_file = temporary / ".git" / "info" / "exclude"
            exclude_file.write_text("snapshot.json\n", encoding="utf-8")
            self._git(["add", "-A"], cwd=temporary)
            self._git(
                ["commit", "--no-verify", "-m", "baseline: SVN working copy snapshot"],
                cwd=temporary,
            )
            commit = self._git(["rev-parse", "HEAD"], cwd=temporary)
            snapshot = {
                "source": str(self.source),
                "commit": commit,
                "excludes": self.excludes,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            (temporary / "snapshot.json").write_text(
                json.dumps(snapshot, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            temporary.rename(self.baseline_repo)
            return commit
        except Exception:
            if temporary.exists():
                shutil.rmtree(temporary, ignore_errors=True)
            raise

    def prepare(self, attempt_id: str, base_commit: str | None = None) -> Worktree:
        baseline = base_commit or self.ensure_baseline()
        return self.git_workspace.prepare(attempt_id, baseline)
