from __future__ import annotations

import json
import subprocess
from pathlib import Path

from app.config.models import CodeSearchConfig
from app.execution.code_search import SembleSearcher


class FakeRunner:
    def __init__(self, outputs: list[tuple[int, object]]) -> None:
        self.outputs = list(outputs)
        self.calls: list[tuple[list[str], dict]] = []

    def __call__(self, cmd, **kwargs):
        self.calls.append((list(cmd), kwargs))
        returncode, payload = self.outputs.pop(0)
        if isinstance(payload, str):
            stdout = payload
        else:
            stdout = json.dumps(payload)
        return subprocess.CompletedProcess(
            cmd, returncode=returncode, stdout=stdout, stderr=""
        )


def result(path: str, start: int, end: int, content: str, score: float = 1.0):
    return {
        "file_path": path,
        "start_line": start,
        "end_line": end,
        "content": content,
        "score": score,
    }


def test_search_merges_queries_dedupes_and_limits_per_file(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    runner = FakeRunner(
        [
            (
                0,
                {
                    "results": [
                        result("src/A.cs", 1, 10, "class A { void One() {} }"),
                        result("src/A.cs", 20, 30, "class A { void Two() {} }"),
                        result("src/A.cs", 40, 50, "class A { void Three() {} }"),
                        result("src/B.cs", 1, 5, "class B {}"),
                    ]
                },
            ),
            (
                0,
                {
                    "results": [
                        result("src/A.cs", 1, 10, "class A { void One() {} }"),
                        result("src/C.cs", 7, 9, "class C {}"),
                    ]
                },
            ),
        ]
    )
    searcher = SembleSearcher(
        tmp_path / "semble", tmp_path / "cache", runner=runner
    )
    config = CodeSearchConfig(top_k=10, max_snippet_lines=20)

    outcome = searcher.search(
        repo, ["first query", "second query", "first query"], config
    )

    assert outcome.status == "ok"
    assert outcome.queries == ("first query", "second query")
    assert [(r.file_path, r.start_line) for r in outcome.results] == [
        ("src/A.cs", 1),
        ("src/A.cs", 20),
        ("src/C.cs", 7),
        ("src/B.cs", 1),
    ]
    assert "HF_HUB_OFFLINE" in runner.calls[0][1]["env"]
    assert runner.calls[0][1]["env"]["SEMBLE_CACHE_LOCATION"] == str(
        tmp_path / "cache"
    )
    block = outcome.prompt_block(12000)
    assert "## Candidate code (Semble pre-retrieval)" in block
    assert "src/A.cs:1-10" in block
    assert "~~~csharp" in block
    assert "class C" in block


def test_search_returns_error_when_all_queries_fail(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    searcher = SembleSearcher(
        tmp_path / "semble",
        tmp_path / "cache",
        runner=FakeRunner([(2, "model missing")]),
    )

    outcome = searcher.search(repo, ["query"], CodeSearchConfig())

    assert outcome.status == "error"
    assert outcome.results == ()
    assert "model missing" in (outcome.reason or "")


def test_search_skips_when_disabled_or_missing_repo(tmp_path: Path) -> None:
    searcher = SembleSearcher(
        tmp_path / "semble",
        tmp_path / "cache",
        runner=FakeRunner([]),
    )

    disabled = searcher.search(
        tmp_path / "repo", ["query"], CodeSearchConfig(enabled=False)
    )
    missing = searcher.search(
        tmp_path / "missing", ["query"], CodeSearchConfig()
    )

    assert disabled.status == "skipped"
    assert missing.status == "skipped"
    assert searcher.runner.calls == []


def test_prompt_block_respects_max_chars(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    long_content = "x" * 5000
    searcher = SembleSearcher(
        tmp_path / "semble",
        tmp_path / "cache",
        runner=FakeRunner(
            [
                (
                    0,
                    {
                        "results": [
                            result("src/A.cs", 1, 10, long_content),
                            result("src/B.cs", 1, 10, long_content),
                        ]
                    },
                )
            ]
        ),
    )

    outcome = searcher.search(
        repo, ["query"], CodeSearchConfig(max_chars=1200)
    )
    block = outcome.prompt_block(1200)

    assert len(block) <= 1200
    assert "src/A.cs" in block


def test_discover_can_be_disabled(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SEMPLE_ENABLED", "0")
    assert SembleSearcher.discover(tmp_path, tmp_path / "runs") is None


def test_discover_uses_configured_binary(monkeypatch, tmp_path: Path) -> None:
    binary = tmp_path / "semble"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setenv("SEMPLE_ENABLED", "1")
    monkeypatch.setenv("SEMPLE_BIN", str(binary))
    monkeypatch.setenv("SEMPLE_CACHE_LOCATION", str(tmp_path / "cache"))

    searcher = SembleSearcher.discover(tmp_path, tmp_path / "runs")

    assert searcher is not None
    assert searcher.binary == binary
    assert searcher.cache_dir == tmp_path / "cache"
