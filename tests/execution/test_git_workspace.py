import subprocess
from pathlib import Path

import pytest

from app.execution.git_workspace import GitWorkspace, WorkspaceError
from app.execution.manifest import ArtifactManifest, validate_artifacts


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
    git(path, "commit", "--no-verify", "-m", "base")
    return path


@pytest.fixture()
def base_commit(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD")


def test_prepare_creates_worktree_from_base(
    repo: Path, base_commit: str, tmp_path: Path
) -> None:
    workspace = GitWorkspace(repo, tmp_path / "worktrees")

    worktree = workspace.prepare("a1", base_commit)

    assert worktree.path.exists()
    assert (worktree.path / "src" / "app.py").read_text(encoding="utf-8") == "RETRY = 0\n"
    assert git(worktree.path, "rev-parse", "HEAD") == base_commit
    assert workspace.is_clean(worktree)


def test_prepare_rejects_unknown_base(repo: Path, tmp_path: Path) -> None:
    workspace = GitWorkspace(repo, tmp_path / "worktrees")

    with pytest.raises(WorkspaceError, match="unknown base commit"):
        workspace.prepare("a1", "deadbeef")


def test_status_reports_dirty_file(
    repo: Path, base_commit: str, tmp_path: Path
) -> None:
    workspace = GitWorkspace(repo, tmp_path / "worktrees")
    worktree = workspace.prepare("a1", base_commit)
    (worktree.path / "src" / "app.py").write_text("RETRY = 3\n", encoding="utf-8")

    assert "M src/app.py" in workspace.status(worktree)
    assert workspace.is_clean(worktree) is False


def test_commit_then_accept_returns_new_commit(
    repo: Path, base_commit: str, tmp_path: Path
) -> None:
    workspace = GitWorkspace(repo, tmp_path / "worktrees")
    worktree = workspace.prepare("a1", base_commit)
    (worktree.path / "src" / "app.py").write_text("RETRY = 3\n", encoding="utf-8")

    commit = workspace.commit(worktree, "dev: set retry")
    accepted = workspace.accept(worktree)

    assert commit == accepted
    assert accepted != base_commit
    assert workspace.is_clean(worktree)
    assert git(worktree.path, "show", f"{accepted}:src/app.py") == "RETRY = 3"


def test_accept_rejects_dirty_worktree(
    repo: Path, base_commit: str, tmp_path: Path
) -> None:
    workspace = GitWorkspace(repo, tmp_path / "worktrees")
    worktree = workspace.prepare("a1", base_commit)
    (worktree.path / "src" / "app.py").write_text("RETRY = 3\n", encoding="utf-8")

    with pytest.raises(WorkspaceError, match="dirty worktree"):
        workspace.accept(worktree)


def test_accept_rejects_unchanged_worktree(
    repo: Path, base_commit: str, tmp_path: Path
) -> None:
    workspace = GitWorkspace(repo, tmp_path / "worktrees")
    worktree = workspace.prepare("a1", base_commit)

    with pytest.raises(WorkspaceError, match="no changes"):
        workspace.accept(worktree)


def test_commit_rejects_no_changes(
    repo: Path, base_commit: str, tmp_path: Path
) -> None:
    workspace = GitWorkspace(repo, tmp_path / "worktrees")
    worktree = workspace.prepare("a1", base_commit)

    with pytest.raises(WorkspaceError, match="no changes"):
        workspace.commit(worktree, "empty")


def test_diff_shows_committed_change(
    repo: Path, base_commit: str, tmp_path: Path
) -> None:
    workspace = GitWorkspace(repo, tmp_path / "worktrees")
    worktree = workspace.prepare("a1", base_commit)
    (worktree.path / "src" / "app.py").write_text("RETRY = 3\n", encoding="utf-8")
    workspace.commit(worktree, "dev: set retry")

    diff = workspace.diff(worktree)

    assert "RETRY = 3" in diff


def test_cleanup_removes_worktree(
    repo: Path, base_commit: str, tmp_path: Path
) -> None:
    workspace = GitWorkspace(repo, tmp_path / "worktrees")
    worktree = workspace.prepare("a1", base_commit)

    workspace.cleanup(worktree)

    assert not worktree.path.exists()
    assert str(worktree.path) not in git(repo, "worktree", "list")


def test_manifest_round_trip_and_validation(tmp_path: Path) -> None:
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    (artifact_dir / "plan.md").write_text("# Plan\n", encoding="utf-8")
    manifest = ArtifactManifest(
        run_id="run-1",
        attempt_id="a1",
        stage="plan",
        base_commit="abc",
        artifacts={"plan.md": "plan.md"},
    )
    manifest_path = artifact_dir / "manifest.json"

    manifest.write(manifest_path)
    loaded = ArtifactManifest.read(manifest_path)

    assert loaded == manifest
    assert validate_artifacts(loaded, artifact_dir, ["plan.md"]) == []


def test_manifest_reports_missing_and_empty_artifacts(tmp_path: Path) -> None:
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    (artifact_dir / "empty.md").write_text("", encoding="utf-8")
    manifest = ArtifactManifest(
        run_id="run-1",
        attempt_id="a1",
        stage="dev",
        artifacts={"empty.md": "empty.md"},
    )

    errors = validate_artifacts(manifest, artifact_dir, ["missing.md", "empty.md"])

    assert any("missing manifest entry: missing.md" in error for error in errors)
    assert any("missing artifact: empty.md" in error for error in errors)


def test_manifest_rejects_path_traversal(tmp_path: Path) -> None:
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text("secret", encoding="utf-8")
    manifest = ArtifactManifest(
        run_id="run-1",
        attempt_id="a1",
        stage="plan",
        artifacts={"plan.md": "../outside.md"},
    )

    errors = validate_artifacts(manifest, artifact_dir, ["plan.md"])

    assert any("escapes artifact directory" in error for error in errors)
