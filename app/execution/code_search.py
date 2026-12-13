from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol

from app.config.models import CodeSearchConfig

_LANGUAGES = {
    ".cs": "csharp",
    ".cshtml": "html",
    ".java": "java",
    ".js": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".py": "python",
    ".go": "go",
    ".rs": "rust",
    ".sql": "sql",
    ".xml": "xml",
    ".html": "html",
}


@dataclass(frozen=True)
class CodeSearchResult:
    file_path: str
    start_line: int
    end_line: int
    content: str
    score: float | None = None


@dataclass(frozen=True)
class CodeSearchOutcome:
    status: str
    queries: tuple[str, ...]
    results: tuple[CodeSearchResult, ...]
    duration_ms: int
    reason: str | None = None
    mirror: dict | None = None

    def summary(self) -> dict:
        files = sorted({result.file_path for result in self.results})
        return {
            "status": self.status,
            "reason": self.reason,
            "query_count": len(self.queries),
            "result_count": len(self.results),
            "files": files[:20],
            "chars": sum(len(result.content) for result in self.results),
            "duration_ms": self.duration_ms,
            "mirror": self.mirror,
        }

    def prompt_block(self, max_chars: int = 12000) -> str:
        if not self.results:
            return ""
        lines = [
            "## Candidate code (Semble pre-retrieval)",
            "Start from these chunks. Do not run repository-wide Grep/Glob or read",
            "whole files. Read only these ranges, or at most ±60 lines around them,",
            "if you need more context. Paths are relative to the current workspace.",
            "",
        ]
        used = sum(len(line) + 1 for line in lines)
        emitted = 0
        for result in self.results:
            language = _LANGUAGES.get(
                Path(result.file_path).suffix.lower(), "text"
            )
            header = (
                f"### {result.file_path}:{result.start_line}-{result.end_line}"
            )
            content = result.content.rstrip()
            fence = "~~~"
            if fence in content:
                fence = "````"
            block = f"{header}\n{fence}{language}\n{content}\n{fence}\n"
            if used + len(block) > max_chars and emitted > 0:
                break
            if len(block) > max_chars:
                block = block[: max(0, max_chars - used)]
            lines.append(block)
            emitted += 1
            used += len(block) + 1
            if used >= max_chars:
                break
        return "\n".join(lines).strip()


def _relative_path(raw: str, repo_path: Path) -> str:
    path = Path(raw)
    if path.is_absolute():
        try:
            path = path.resolve().relative_to(repo_path.resolve())
        except (OSError, ValueError):
            return path.name
    text = path.as_posix()
    return text[2:] if text.startswith("./") else text


@dataclass(frozen=True)
class MirrorStatus:
    path: Path
    status: str
    files: int
    bytes: int
    commit: str | None
    duration_ms: int


class SourceMirror:
    """Keep a source-only copy on local disk for fast Semble indexing.

    /mnt/d is a 9p mount with thousands of small files; stat-ing it on every
    search is the bottleneck.  The mirror is keyed by project and baseline
    commit, so subsequent plans skip the copy entirely.
    """

    MARKER = ".semble-mirror.json"

    def __init__(self, root: Path) -> None:
        self.root = Path(root).expanduser().resolve()
        self._lock = threading.Lock()

    @staticmethod
    def _git_head(source: Path) -> str | None:
        try:
            proc = subprocess.run(
                ["git", "-C", str(source), "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode != 0:
            return None
        value = proc.stdout.strip()
        return value or None

    def prepare(
        self,
        source: Path,
        *,
        key: str,
        extensions: list[str],
        exclude_dirs: list[str],
    ) -> MirrorStatus:
        started = time.monotonic()
        source = Path(source)
        suffix_set = {
            value.lower() if value.startswith(".") else f".{value.lower()}"
            for value in extensions
            if value.strip()
        }
        if not suffix_set:
            raise ValueError("mirror_extensions must not be empty")
        safe_key = re.sub(r"[^A-Za-z0-9_.-]+", "_", key).strip("._") or "project"
        destination = self.root / safe_key
        marker_path = destination / self.MARKER
        commit = self._git_head(source)
        with self._lock:
            if commit is not None and marker_path.is_file():
                try:
                    marker = json.loads(
                        marker_path.read_text(encoding="utf-8")
                    )
                except (OSError, json.JSONDecodeError):
                    marker = {}
                if (
                    marker.get("source") == str(source.resolve())
                    and marker.get("commit") == commit
                    and set(marker.get("extensions") or []) == suffix_set
                    and destination.is_dir()
                ):
                    return MirrorStatus(
                        path=destination,
                        status="ready",
                        files=int(marker.get("files") or 0),
                        bytes=int(marker.get("bytes") or 0),
                        commit=commit,
                        duration_ms=int((time.monotonic() - started) * 1000),
                    )

            destination.mkdir(parents=True, exist_ok=True)
            seen: set[str] = set()
            files = 0
            total_bytes = 0
            source_resolved = source.resolve()
            for dirpath, dirnames, filenames in os.walk(source):
                dirnames[:] = [
                    name
                    for name in dirnames
                    if name not in exclude_dirs and name != ".git"
                ]
                for filename in filenames:
                    source_path = Path(dirpath) / filename
                    suffix = source_path.suffix.lower()
                    if suffix not in suffix_set:
                        continue
                    try:
                        stat = source_path.stat()
                        relative = source_path.relative_to(source)
                    except (OSError, ValueError):
                        continue
                    seen.add(relative.as_posix())
                    files += 1
                    total_bytes += stat.st_size
                    target = destination / relative
                    try:
                        target_stat = target.stat()
                    except OSError:
                        target_stat = None
                    if (
                        target_stat is not None
                        and target_stat.st_size == stat.st_size
                        and target_stat.st_mtime_ns >= stat.st_mtime_ns
                    ):
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source_path, target)

            for dirpath, _dirnames, filenames in os.walk(destination):
                for filename in filenames:
                    if filename == self.MARKER:
                        continue
                    path = Path(dirpath) / filename
                    if path.suffix.lower() not in suffix_set:
                        continue
                    try:
                        relative = path.relative_to(destination).as_posix()
                    except ValueError:
                        continue
                    if relative not in seen:
                        try:
                            path.unlink()
                        except OSError:
                            pass

            marker = {
                "source": str(source_resolved),
                "commit": commit,
                "extensions": sorted(suffix_set),
                "files": files,
                "bytes": total_bytes,
            }
            temporary = marker_path.with_suffix(".tmp")
            temporary.write_text(
                json.dumps(marker, ensure_ascii=False), encoding="utf-8"
            )
            temporary.replace(marker_path)
            return MirrorStatus(
                path=destination,
                status="synced",
                files=files,
                bytes=total_bytes,
                commit=commit,
                duration_ms=int((time.monotonic() - started) * 1000),
            )


class CodeSearcher(Protocol):
    def search(
        self,
        repo_path: Path,
        queries: list[str],
        config: CodeSearchConfig,
        *,
        project_id: str | None = None,
    ) -> CodeSearchOutcome: ...


Runner = Callable[..., subprocess.CompletedProcess]


class SembleSearcher:
    """Run Semble's local CLI and turn its JSON output into prompt context."""

    def __init__(
        self,
        binary: Path,
        cache_dir: Path,
        *,
        mirror: SourceMirror | None = None,
        runner: Runner | None = None,
    ) -> None:
        self.binary = Path(binary)
        self.cache_dir = Path(cache_dir).expanduser().resolve()
        self.mirror = mirror
        self.runner = runner or subprocess.run

    @classmethod
    def discover(
        cls, project_root: Path, runs_root: Path
    ) -> SembleSearcher | None:
        if os.environ.get("SEMPLE_ENABLED", "1").lower() in (
            "0",
            "false",
            "no",
            "off",
        ):
            return None
        configured = os.environ.get("SEMPLE_BIN", "").strip()
        candidates = [
            Path(configured) if configured else None,
            Path(project_root) / ".semble-venv" / "bin" / "semble",
            Path(shutil.which("semble")) if shutil.which("semble") else None,
        ]
        binary = next(
            (
                candidate
                for candidate in candidates
                if candidate is not None and candidate.is_file()
            ),
            None,
        )
        if binary is None:
            return None
        cache = os.environ.get("SEMPLE_CACHE_LOCATION", "").strip()
        cache_dir = Path(cache) if cache else Path(runs_root) / ".semble-cache"
        mirror_root = os.environ.get("SEMPLE_MIRROR_ROOT", "").strip()
        mirror = SourceMirror(
            Path(mirror_root)
            if mirror_root
            else Path.home()
            / ".cache"
            / "jira-mission-control"
            / "code-mirror"
        )
        return cls(binary, cache_dir, mirror=mirror)

    def _run(
        self,
        query: str,
        repo_path: Path,
        config: CodeSearchConfig,
    ) -> list[CodeSearchResult]:
        cmd = [
            str(self.binary),
            "search",
            query,
            str(repo_path),
            "--top-k",
            str(config.top_k),
            "--max-snippet-lines",
            str(config.max_snippet_lines),
            "--format",
            "json",
            "--content",
            "code",
        ]
        env = os.environ.copy()
        env["SEMBLE_CACHE_LOCATION"] = str(self.cache_dir)
        # Retrieval must remain local.  Models are pre-provisioned; if they are
        # missing Semble fails and the caller falls back to normal exploration.
        env["HF_HUB_OFFLINE"] = "1"
        env.setdefault("SEMBLE_INDEX_WORKERS", "4")
        proc = self.runner(
            cmd,
            capture_output=True,
            text=True,
            timeout=config.timeout_sec,
            env=env,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()[:500]
            raise RuntimeError(detail or f"semble exited {proc.returncode}")
        try:
            payload = json.loads(proc.stdout or "{}")
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"invalid semble output: {exc}") from exc
        results: list[CodeSearchResult] = []
        for raw in payload.get("results") or []:
            if not isinstance(raw, dict):
                continue
            file_path = str(raw.get("file_path") or "")
            content = raw.get("content")
            try:
                start = int(raw.get("start_line"))
                end = int(raw.get("end_line"))
            except (TypeError, ValueError):
                continue
            if not file_path or not isinstance(content, str) or not content:
                continue
            file_path = _relative_path(file_path, repo_path)
            results.append(
                CodeSearchResult(
                    file_path=file_path,
                    start_line=start,
                    end_line=end,
                    content=content,
                    score=(
                        float(raw["score"])
                        if isinstance(raw.get("score"), (int, float))
                        else None
                    ),
                )
            )
        return results

    def search(
        self,
        repo_path: Path,
        queries: list[str],
        config: CodeSearchConfig,
        *,
        project_id: str | None = None,
    ) -> CodeSearchOutcome:
        started = time.monotonic()
        repo_path = Path(repo_path)
        unique_queries = tuple(
            dict.fromkeys(query.strip() for query in queries if query.strip())
        )[:4]
        if not config.enabled or not unique_queries or not repo_path.exists():
            return CodeSearchOutcome(
                status="skipped",
                queries=unique_queries,
                results=(),
                duration_ms=int((time.monotonic() - started) * 1000),
                reason="code search disabled or no query/repo",
            )
        index_path = repo_path
        mirror_info: dict | None = None
        if config.mirror and self.mirror is not None and project_id:
            try:
                mirror_status = self.mirror.prepare(
                    repo_path,
                    key=project_id,
                    extensions=config.mirror_extensions,
                    exclude_dirs=config.mirror_exclude_dirs,
                )
            except Exception as exc:
                return CodeSearchOutcome(
                    status="error",
                    queries=unique_queries,
                    results=(),
                    duration_ms=int((time.monotonic() - started) * 1000),
                    reason=f"source mirror failed: {str(exc)[:300]}",
                )
            index_path = mirror_status.path
            mirror_info = {
                "status": mirror_status.status,
                "files": mirror_status.files,
                "bytes": mirror_status.bytes,
                "duration_ms": mirror_status.duration_ms,
                "commit": mirror_status.commit,
            }
        merged: list[list[CodeSearchResult]] = []
        errors: list[str] = []
        for query in unique_queries:
            try:
                merged.append(self._run(query, index_path, config))
            except Exception as exc:
                errors.append(str(exc)[:300])
        if errors and not any(merged):
            return CodeSearchOutcome(
                status="error",
                queries=unique_queries,
                results=(),
                duration_ms=int((time.monotonic() - started) * 1000),
                reason="; ".join(errors),
                mirror=mirror_info,
            )
        seen: set[tuple[str, int, int]] = set()
        per_file: dict[str, int] = {}
        selected: list[CodeSearchResult] = []
        # Round-robin so a weak first query cannot crowd out a precise
        # identifier query; each query contributes its best results.
        max_rank = max((len(results) for results in merged), default=0)
        for rank in range(max_rank):
            for results in merged:
                if rank >= len(results):
                    continue
                result = results[rank]
                key = (result.file_path, result.start_line, result.end_line)
                if key in seen:
                    continue
                if per_file.get(result.file_path, 0) >= 2:
                    continue
                seen.add(key)
                per_file[result.file_path] = (
                    per_file.get(result.file_path, 0) + 1
                )
                selected.append(result)
                if len(selected) >= config.top_k:
                    break
            if len(selected) >= config.top_k:
                break
        return CodeSearchOutcome(
            status="ok" if selected else "skipped",
            queries=unique_queries,
            results=tuple(selected),
            duration_ms=int((time.monotonic() - started) * 1000),
            reason="; ".join(errors) if errors else None,
            mirror=mirror_info,
        )
