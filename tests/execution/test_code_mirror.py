from __future__ import annotations

import json
import subprocess
from pathlib import Path

from app.config.models import CodeSearchConfig
from app.execution.code_search import SembleSearcher, SourceMirror


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


def make_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "A.cs").write_text("class A {}\n", encoding="utf-8")
    (repo / "src" / "B.txt").write_text("not source\n", encoding="utf-8")
    (repo / "bin").mkdir()
    (repo / "bin" / "Generated.cs").write_text("class G {}\n", encoding="utf-8")
    (repo / "obj").mkdir()
    (repo / "obj" / "Temp.cs").write_text("class T {}\n", encoding="utf-8")
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.email", "test@example.local")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "commit.gpgsign", "false")
    git(repo, "add", "-A")
    git(repo, "commit", "--no-verify", "-m", "base")
    return repo


def test_mirror_copies_selected_extensions_and_skips_excluded_dirs(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path)
    mirror = SourceMirror(tmp_path / "mirror")

    status = mirror.prepare(
        repo,
        key="DEMO",
        extensions=[".cs"],
        exclude_dirs=["bin", "obj"],
    )

    assert status.status == "synced"
    assert status.files == 1
    assert (status.path / "src" / "A.cs").exists()
    assert not (status.path / "src" / "B.txt").exists()
    assert not (status.path / "bin" / "Generated.cs").exists()
    assert not (status.path / "obj" / "Temp.cs").exists()
    marker = json.loads(
        (status.path / SourceMirror.MARKER).read_text(encoding="utf-8")
    )
    assert marker["commit"]


def test_mirror_reuses_unchanged_commit(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    mirror = SourceMirror(tmp_path / "mirror")
    first = mirror.prepare(
        repo, key="DEMO", extensions=[".cs"], exclude_dirs=["bin", "obj"]
    )

    second = mirror.prepare(
        repo, key="DEMO", extensions=[".cs"], exclude_dirs=["bin", "obj"]
    )

    assert first.status == "synced"
    assert second.status == "ready"
    assert second.files == first.files
    assert second.commit == first.commit


def test_mirror_syncs_a_new_commit_and_removes_stale_files(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path)
    mirror = SourceMirror(tmp_path / "mirror")
    first = mirror.prepare(
        repo, key="DEMO", extensions=[".cs"], exclude_dirs=["bin", "obj"]
    )
    (repo / "src" / "A.cs").write_text("class A { int X; }\n", encoding="utf-8")
    (repo / "src" / "New.cs").write_text("class N {}\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "--no-verify", "-m", "update")

    second = mirror.prepare(
        repo, key="DEMO", extensions=[".cs"], exclude_dirs=["bin", "obj"]
    )

    assert second.status == "synced"
    assert "int X" in (second.path / "src" / "A.cs").read_text(encoding="utf-8")
    assert (second.path / "src" / "New.cs").exists()
    assert second.files == 2
    assert first.path == second.path


def test_semble_searcher_indexes_the_mirror(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)

    class Runner:
        def __init__(self) -> None:
            self.cmd: list[str] = []

        def __call__(self, cmd, **kwargs):
            self.cmd = list(cmd)
            return subprocess.CompletedProcess(
                cmd,
                returncode=0,
                stdout=json.dumps(
                    {
                        "results": [
                            {
                                "file_path": "src/A.cs",
                                "start_line": 1,
                                "end_line": 1,
                                "content": "class A {}",
                                "score": 1.0,
                            }
                        ]
                    }
                ),
                stderr="",
            )

    runner = Runner()
    searcher = SembleSearcher(
        tmp_path / "semble",
        tmp_path / "cache",
        mirror=SourceMirror(tmp_path / "mirror"),
        runner=runner,
    )

    outcome = searcher.search(
        repo,
        ["class A"],
        CodeSearchConfig(mirror_extensions=[".cs"], mirror_exclude_dirs=["bin", "obj"]),
        project_id="DEMO",
    )

    assert outcome.status == "ok"
    assert outcome.mirror is not None
    assert outcome.mirror["status"] == "synced"
    assert str(tmp_path / "mirror" / "DEMO") in runner.cmd[3]
    assert outcome.results[0].file_path == "src/A.cs"
