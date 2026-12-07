import subprocess
from pathlib import Path

import pytest

from app.execution.clone_workspace import CloneWorkspace
from app.execution.git_workspace import WorkspaceError


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "-b", "main")
    git(path, "config", "user.email", "test@example.local")
    git(path, "config", "user.name", "Test")
    git(path, "config", "commit.gpgsign", "false")
    (path / "src").mkdir()
    (path / "src" / "app.py").write_text("RETRY = 0\n", encoding="utf-8")
    git(path, "add", "-A")
    git(path, "commit", "-m", "base")
    return path


def test_clone_has_git_dir_inside_workspace(repo: Path, tmp_path: Path) -> None:
    workspace = CloneWorkspace(repo, tmp_path / "worktrees")
    base = git(repo, "rev-parse", "HEAD")

    worktree = workspace.prepare("a1", base)

    assert (worktree.path / ".git").is_dir()
    assert (worktree.path / "src" / "app.py").exists()
    assert git(worktree.path, "rev-parse", "HEAD") == base


def test_clone_allows_commit_and_accept(repo: Path, tmp_path: Path) -> None:
    workspace = CloneWorkspace(repo, tmp_path / "worktrees")
    base = git(repo, "rev-parse", "HEAD")
    worktree = workspace.prepare("a1", base)
    (worktree.path / "src" / "app.py").write_text("RETRY = 3\n", encoding="utf-8")

    commit = workspace.commit(worktree, "dev: set retry")

    assert workspace.accept(worktree) == commit
    assert workspace.diff(worktree)


def test_clone_rejects_unknown_base(repo: Path, tmp_path: Path) -> None:
    workspace = CloneWorkspace(repo, tmp_path / "worktrees")

    with pytest.raises(WorkspaceError, match="unknown base commit"):
        workspace.prepare("a1", "deadbeef")


def test_clone_cleanup(repo: Path, tmp_path: Path) -> None:
    workspace = CloneWorkspace(repo, tmp_path / "worktrees")
    worktree = workspace.prepare("a1", git(repo, "rev-parse", "HEAD"))

    workspace.cleanup(worktree)

    assert not worktree.path.exists()
