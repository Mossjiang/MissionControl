import json
import subprocess
from pathlib import Path

import pytest

from app.execution.git_workspace import WorkspaceError
from app.execution.multi_workspace import MultiRepoWorkspace, RepoUnit


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


def make_repo(path: Path, marker: str) -> Path:
    path.mkdir(parents=True)
    git(path, "init", "-b", "main")
    git(path, "config", "user.email", "test@example.local")
    git(path, "config", "user.name", "Test")
    git(path, "config", "commit.gpgsign", "false")
    (path / "src").mkdir()
    (path / "src" / "app.py").write_text(f"MARKER = {marker!r}\n", encoding="utf-8")
    git(path, "add", "-A")
    git(path, "commit", "--no-verify", "-m", "base")
    return path


@pytest.fixture()
def sources(tmp_path: Path) -> tuple[Path, Path]:
    backend = make_repo(tmp_path / "src" / "backend", "backend")
    frontend = make_repo(tmp_path / "src" / "frontend", "frontend")
    (backend / "bin").mkdir()
    (backend / "bin" / "app.dll").write_text("dll", encoding="utf-8")
    (backend / "node_modules").mkdir()
    (backend / "node_modules" / "pkg").write_text("pkg", encoding="utf-8")
    (frontend / "dist").mkdir()
    (frontend / "dist" / "index.js").write_text("js", encoding="utf-8")
    (frontend / "node_modules").mkdir()
    (frontend / "node_modules" / "pkg").write_text("pkg", encoding="utf-8")
    return backend, frontend


@pytest.fixture()
def workspace(sources: tuple[Path, Path], tmp_path: Path) -> MultiRepoWorkspace:
    backend, frontend = sources
    return MultiRepoWorkspace(
        units=[
            RepoUnit(name="backend", path="backend", source_path=backend),
            RepoUnit(name="frontend", path="frontend", source_path=frontend),
        ],
        workspace_root=tmp_path / "worktrees",
        excludes=["node_modules", "dist", "bin", "obj"],
    )


def test_prepare_copies_units_and_excludes_dependencies(
    workspace: MultiRepoWorkspace
) -> None:
    worktree = workspace.prepare("a1")

    backend = worktree.units["backend"].path
    frontend = worktree.units["frontend"].path
    assert (backend / "src" / "app.py").exists()
    assert (frontend / "src" / "app.py").exists()
    assert (backend / ".git").is_dir()
    assert not (backend / "node_modules").exists()
    assert not (backend / "bin").exists()
    assert not (frontend / "node_modules").exists()
    assert not (frontend / "dist").exists()
    assert workspace.is_clean(worktree.units["backend"])
    assert workspace.is_clean(worktree.units["frontend"])


def test_commit_and_diff_are_per_unit(workspace: MultiRepoWorkspace) -> None:
    worktree = workspace.prepare("a1")
    backend = worktree.units["backend"]
    frontend = worktree.units["frontend"]
    (backend.path / "src" / "app.py").write_text("MARKER = 'backend-2'\n", encoding="utf-8")
    (frontend.path / "src" / "app.py").write_text("MARKER = 'frontend-2'\n", encoding="utf-8")

    backend_commit = workspace.commit(backend, "dev: backend")
    frontend_commit = workspace.commit(frontend, "dev: frontend")

    assert backend_commit != frontend_commit
    assert "backend-2" in workspace.diff(backend)
    assert "backend-2" not in workspace.diff(frontend)
    assert "frontend-2" in workspace.diff(frontend)


def test_accept_rejects_dirty_unit(workspace: MultiRepoWorkspace) -> None:
    worktree = workspace.prepare("a1")
    backend = worktree.units["backend"]
    (backend.path / "src" / "app.py").write_text("MARKER = 'dirty'\n", encoding="utf-8")

    with pytest.raises(WorkspaceError, match="dirty worktree"):
        workspace.accept(backend)


def test_second_attempt_starts_from_previous_workspace(
    workspace: MultiRepoWorkspace
) -> None:
    first = workspace.prepare("a1")
    backend = first.units["backend"]
    (backend.path / "src" / "app.py").write_text("MARKER = 'accepted'\n", encoding="utf-8")
    workspace.commit(backend, "dev: accepted")
    accepted = workspace.accept(backend)

    second = workspace.prepare("a2", baseline_root=first.root)

    assert second.units["backend"].base_commit == accepted
    assert (
        second.units["backend"].path / "src" / "app.py"
    ).read_text(encoding="utf-8") == "MARKER = 'accepted'\n"
    assert workspace.is_clean(second.units["backend"])
    assert workspace.is_clean(second.units["frontend"])


def test_one_unit_accept_does_not_commit_another(
    workspace: MultiRepoWorkspace,
) -> None:
    worktree = workspace.prepare("a1")
    backend = worktree.units["backend"]
    frontend = worktree.units["frontend"]
    (backend.path / "src" / "app.py").write_text("MARKER = 'accepted'\n", encoding="utf-8")
    (frontend.path / "src" / "app.py").write_text("MARKER = 'dirty'\n", encoding="utf-8")
    workspace.commit(backend, "dev: backend")

    accepted = workspace.accept(backend)

    assert accepted
    assert workspace.is_clean(backend)
    assert not workspace.is_clean(frontend)
    with pytest.raises(WorkspaceError, match="dirty worktree"):
        workspace.accept(frontend)


def test_manifest_records_both_units(workspace: MultiRepoWorkspace, tmp_path: Path) -> None:
    worktree = workspace.prepare("a1")
    backend = worktree.units["backend"]
    (backend.path / "src" / "app.py").write_text("MARKER = 'accepted'\n", encoding="utf-8")
    workspace.commit(backend, "dev: accepted")
    workspace.accept(backend)

    manifest = workspace.manifest(worktree, run_id="run-1", stage="dev")
    path = manifest.write(tmp_path / "manifest.json")
    loaded = json.loads(path.read_text(encoding="utf-8"))

    assert loaded["attempt_id"] == "a1"
    assert loaded["units"]["backend"]["changed"] is True
    assert loaded["units"]["backend"]["result_commit"]
    assert loaded["units"]["frontend"]["changed"] is False
    assert loaded["units"]["frontend"]["base_commit"]


def test_cleanup_removes_all_units(workspace: MultiRepoWorkspace) -> None:
    worktree = workspace.prepare("a1")

    workspace.cleanup(worktree)

    assert not worktree.root.exists()


def test_rejects_absolute_or_traversal_unit_paths(
    sources: tuple[Path, Path], tmp_path: Path
) -> None:
    backend, _ = sources

    with pytest.raises(WorkspaceError, match="relative"):
        MultiRepoWorkspace(
            units=[RepoUnit(name="backend", path="/tmp/escape", source_path=backend)],
            workspace_root=tmp_path / "worktrees",
        )
