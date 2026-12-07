import json
import subprocess
from pathlib import Path

import pytest

from app.execution.svn_snapshot import SvnSnapshotWorkspace


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


@pytest.fixture()
def source(tmp_path: Path) -> Path:
    root = tmp_path / "demo-project"
    (root / "src.java" / "erp").mkdir(parents=True)
    (root / "src.java" / "erp" / "pom.xml").write_text("<project/>", encoding="utf-8")
    (root / "src.dotnet" / "bin").mkdir(parents=True)
    (root / "src.dotnet" / "bin" / "app.dll").write_text("binary", encoding="utf-8")
    (root / "src.dotnet" / "obj").mkdir(parents=True)
    (root / "src.dotnet" / "obj" / "cache").write_text("cache", encoding="utf-8")
    (root / "src.web" / "ActLib").mkdir(parents=True)
    (root / "src.web" / "ActLib" / "Act.Core.dll").write_text("dll", encoding="utf-8")
    (root / ".svn").mkdir()
    (root / ".svn" / "entries").write_text("svn metadata", encoding="utf-8")
    (root / "data").mkdir()
    (root / "data" / "runtime.db").write_text("db", encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs" / "pricing.md").write_text("# Pricing", encoding="utf-8")
    return root


def test_bootstrap_excludes_svn_build_outputs_and_data(
    source: Path, tmp_path: Path
) -> None:
    workspace = SvnSnapshotWorkspace(
        source=source,
        baseline_repo=tmp_path / "baseline",
        workspace_root=tmp_path / "worktrees",
        excludes=[".svn", "**/bin", "**/obj", "data"],
    )

    commit = workspace.ensure_baseline()

    baseline = tmp_path / "baseline"
    assert (baseline / "src.java" / "erp" / "pom.xml").exists()
    assert (baseline / "src.web" / "ActLib" / "Act.Core.dll").exists()
    assert (baseline / "docs" / "pricing.md").exists()
    assert not (baseline / ".svn").exists()
    assert not (baseline / "src.dotnet" / "bin").exists()
    assert not (baseline / "src.dotnet" / "obj").exists()
    assert not (baseline / "data").exists()
    assert git(baseline, "rev-parse", "HEAD") == commit


def test_bootstrap_is_idempotent_and_keeps_first_snapshot(
    source: Path, tmp_path: Path
) -> None:
    workspace = SvnSnapshotWorkspace(
        source=source,
        baseline_repo=tmp_path / "baseline",
        workspace_root=tmp_path / "worktrees",
        excludes=[".svn", "**/bin", "**/obj", "data"],
    )
    first = workspace.ensure_baseline()
    (source / "docs" / "new.md").write_text("new", encoding="utf-8")

    second = workspace.ensure_baseline()

    assert second == first
    assert not (tmp_path / "baseline" / "docs" / "new.md").exists()


def test_snapshot_manifest_records_source_and_excludes(
    source: Path, tmp_path: Path
) -> None:
    workspace = SvnSnapshotWorkspace(
        source=source,
        baseline_repo=tmp_path / "baseline",
        workspace_root=tmp_path / "worktrees",
        excludes=[".svn", "**/bin"],
    )

    commit = workspace.ensure_baseline()
    manifest = json.loads(
        (tmp_path / "baseline" / "snapshot.json").read_text(encoding="utf-8")
    )

    assert manifest["commit"] == commit
    assert manifest["source"] == str(source)
    assert manifest["excludes"] == [".svn", "**/bin"]


def test_prepare_worktree_from_baseline(source: Path, tmp_path: Path) -> None:
    workspace = SvnSnapshotWorkspace(
        source=source,
        baseline_repo=tmp_path / "baseline",
        workspace_root=tmp_path / "worktrees",
        excludes=[".svn", "**/bin", "**/obj", "data"],
    )

    worktree = workspace.prepare("a1")

    assert worktree.path.exists()
    assert (worktree.path / "src.java" / "erp" / "pom.xml").exists()
    assert not (worktree.path / ".svn").exists()
    assert git(worktree.path, "rev-parse", "HEAD") == worktree.base_commit
    assert workspace.git_workspace.is_clean(worktree)
