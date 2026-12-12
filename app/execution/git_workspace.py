from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from app.execution.paths import wsl_to_win


class WorkspaceError(RuntimeError):
    """Raised when a worktree operation violates the attempt contract."""


@dataclass(frozen=True)
class Worktree:
    attempt_id: str
    path: Path
    branch: str
    base_commit: str


class GitWorkspace:
    def __init__(
        self,
        repo_path: str | Path,
        workspace_root: str | Path,
        *,
        git_executable: str | None = None,
        windows_paths: bool = False,
    ) -> None:
        self.repo_path = Path(repo_path).resolve()
        self.workspace_root = Path(workspace_root).resolve()
        self.git_executable = git_executable
        self.windows_paths = windows_paths

    def _run_git(
        self, args: list[str], *, cwd: Path | None = None
    ) -> subprocess.CompletedProcess:
        mapped_args = (
            [wsl_to_win(argument) if argument.startswith("/mnt/") else argument for argument in args]
            if self.windows_paths
            else args
        )
        command = [self.git_executable or "git", *mapped_args]
        return subprocess.run(
            command,
            cwd=cwd or self.repo_path,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

    def _git(self, args: list[str], *, cwd: Path | None = None, check: bool = True) -> str:
        result = self._run_git(args, cwd=cwd)
        if check and result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            raise WorkspaceError(
                f"git {' '.join(args)} failed ({result.returncode}): {detail}"
            )
        return result.stdout.strip()

    def prepare(self, attempt_id: str, base_commit: str) -> Worktree:
        if not self._is_valid_commit(base_commit):
            raise WorkspaceError(f"unknown base commit: {base_commit}")

        path = self.workspace_root / attempt_id
        if path.exists():
            raise WorkspaceError(f"worktree already exists: {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        branch = f"attempt-{attempt_id}"
        self._git(
            ["worktree", "add", "--relative-paths", "-b", branch, str(path), base_commit],
        )
        # Git 2.53 writes extensions.relativeworktrees; Windows Git 2.43
        # rejects it even though it can resolve the relative gitdir.
        self._git(
            ["config", "--unset", "extensions.relativeworktrees"], check=False
        )
        return Worktree(
            attempt_id=attempt_id,
            path=path,
            branch=branch,
            base_commit=base_commit,
        )

    def _is_valid_commit(self, commit: str) -> bool:
        return self._run_git(
            ["cat-file", "-e", f"{commit}^{{commit}}"]
        ).returncode == 0

    def status(self, worktree: Worktree) -> str:
        return self._git(["status", "--porcelain"], cwd=worktree.path)

    def is_clean(self, worktree: Worktree) -> bool:
        return not self.status(worktree)

    def head(self, worktree: Worktree) -> str:
        return self._git(["rev-parse", "HEAD"], cwd=worktree.path)

    def has_commit(self, commit: str) -> bool:
        return self._is_valid_commit(commit)

    def has_commit_in(self, worktree: Worktree, commit: str) -> bool:
        return self._run_git(
            ["cat-file", "-e", f"{commit}^{{commit}}"], cwd=worktree.path
        ).returncode == 0

    def changed_files(self, base: str, result: str) -> list[str]:
        output = self._git(["diff", "--name-only", base, result])
        return [line.strip() for line in output.splitlines() if line.strip()]

    def commit(self, worktree: Worktree, message: str) -> str:
        status = self.status(worktree)
        if not status:
            raise WorkspaceError("no changes to commit")
        self._git(["add", "-A"], cwd=worktree.path)
        self._git(
            ["commit", "--no-verify", "-m", message],
            cwd=worktree.path,
        )
        return self._git(["rev-parse", "HEAD"], cwd=worktree.path)

    def stage_all(self, worktree: Worktree) -> None:
        """Stage tracked and untracked changes so a patch includes new files."""
        self._git(["add", "-A"], cwd=worktree.path)

    def diff_staged(self, worktree: Worktree) -> str:
        """Diff the index against the worktree's base commit.

        Call :meth:`stage_all` first to include untracked files.
        """
        return self._git(
            ["diff", "--cached", worktree.base_commit, "--"],
            cwd=worktree.path,
        )

    def apply_patch(self, worktree: Worktree, patch_text: str) -> None:
        """Apply a saved attempt diff to a fresh workspace.

        Failure is explicit: the caller records ``patch_apply_failed`` and does
        not silently fall back to a clean restart.
        """
        if not patch_text.strip():
            raise WorkspaceError("patch is empty")
        if not patch_text.endswith("\n"):
            # ``git diff`` output is stripped of its trailing newline when
            # captured as text; ``git apply`` needs it to parse the last line.
            patch_text += "\n"
        command = [self.git_executable or "git", "apply", "--whitespace=nowarn", "-"]
        completed = subprocess.run(
            command,
            cwd=worktree.path,
            input=patch_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout).strip()
            raise WorkspaceError(
                f"git apply failed ({completed.returncode}): {detail[:1000]}"
            )

    def accept(self, worktree: Worktree) -> str:
        status = self.status(worktree)
        if status:
            raise WorkspaceError(
                "dirty worktree: " + status.replace("\n", "; ")
            )
        head = self._git(["rev-parse", "HEAD"], cwd=worktree.path)
        if head == worktree.base_commit:
            raise WorkspaceError("no changes accepted: worktree is at base commit")
        return head

    def diff(self, worktree: Worktree) -> str:
        return self._git(
            ["diff", worktree.base_commit, "--"],
            cwd=worktree.path,
        )

    def cleanup(self, worktree: Worktree) -> None:
        self._git(
            ["worktree", "remove", "--force", str(worktree.path)],
            check=False,
        )
        if worktree.path.exists():
            raise WorkspaceError(f"failed to remove worktree: {worktree.path}")
