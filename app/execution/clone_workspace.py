from __future__ import annotations

import subprocess
import shutil
from pathlib import Path

from app.execution.git_workspace import GitWorkspace, Worktree, WorkspaceError
from app.execution.paths import wsl_to_win


class CloneWorkspace(GitWorkspace):
    """Per-attempt local clone.

    Unlike a git worktree, the .git directory lives inside the attempt
    workspace. Sandboxed agents (dsh workspace-write) can therefore write
    index.lock and commit objects without needing access to a gitdir outside
    the workspace.
    """

    def prepare(self, attempt_id: str, base_commit: str) -> Worktree:
        if not self.has_commit(base_commit):
            raise WorkspaceError(f"unknown base commit: {base_commit}")
        path = self.workspace_root / attempt_id
        if path.exists():
            raise WorkspaceError(f"workspace already exists: {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        if self.windows_paths:
            return self._prepare_windows_copy(attempt_id, base_commit, path)
        self._git(
            ["clone", "--local", "--no-checkout", str(self.repo_path), str(path)],
            cwd=self.repo_path.parent,
        )
        branch = f"attempt-{attempt_id}"
        self._git(["checkout", "-b", branch, base_commit], cwd=path)
        self._git(["remote", "remove", "origin"], cwd=path, check=False)
        self._configure_clone(path)
        return Worktree(
            attempt_id=attempt_id,
            path=path,
            branch=branch,
            base_commit=base_commit,
        )

    def _prepare_windows_copy(
        self, attempt_id: str, base_commit: str, path: Path
    ) -> Worktree:
        source = wsl_to_win(str(self.repo_path))
        destination = wsl_to_win(str(path))
        completed = subprocess.run(
            [
                "/mnt/c/Windows/System32/robocopy.exe",
                source,
                destination,
                "/E",
                "/COPY:DAT",
                "/R:1",
                "/W:1",
                "/NFL",
                "/NDL",
                "/NJH",
                "/NJS",
                "/NP",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if completed.returncode > 7:
            shutil.rmtree(path, ignore_errors=True)
            raise WorkspaceError(
                f"robocopy failed ({completed.returncode}): {completed.stdout[-500:]}"
            )
        head = self._git(["rev-parse", "HEAD"], cwd=path)
        if head != base_commit:
            self._git(["checkout", "--detach", base_commit], cwd=path)
        self._configure_clone(path)
        return Worktree(
            attempt_id=attempt_id,
            path=path,
            branch="main",
            base_commit=base_commit,
        )

    def _configure_clone(self, path: Path) -> None:
        self._git(["config", "user.email", "mission-control@local"], cwd=path)
        self._git(["config", "user.name", "Jira Mission Control"], cwd=path)
        self._git(["config", "commit.gpgsign", "false"], cwd=path)

    def accept(self, worktree: Worktree) -> str:
        commit = super().accept(worktree)
        # Make the accepted commit available to the baseline repo so the next
        # attempt (and the test clone) can start from it.
        self._git(
            [
                "fetch",
                str(worktree.path),
                f"{worktree.branch}:refs/attempts/{worktree.attempt_id}",
            ],
            cwd=self.repo_path,
        )
        return commit

    def cleanup(self, worktree: Worktree) -> None:
        shutil.rmtree(worktree.path, ignore_errors=True)
        if worktree.path.exists():
            raise WorkspaceError(f"failed to remove workspace: {worktree.path}")
