"""File-backed Jira state for the local sandbox.

The real MCP server talks to Jira over HTTP.  The sandbox server keeps the same
tool surface but persists everything under a local state directory so runs are
isolated, repeatable, and never touch a real Jira instance.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

try:  # pragma: no cover - the sandbox runs on Linux/WSL
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]


DEFAULT_ISSUES_FILE = Path(__file__).with_name("issues.json")
DEFAULT_STATE_DIR = Path(__file__).resolve().parents[1] / ".state" / "fake_jira"
IMAGE_EXTENSIONS = {".gif", ".jpeg", ".jpg", ".png", ".webp"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class FakeJiraError(ValueError):
    """Raised when a fake Jira tool call is invalid."""


class FakeJiraStore:
    def __init__(
        self,
        state_dir: str | Path | None = None,
        *,
        issues_file: str | Path | None = None,
        allowed_roots: list[str] | None = None,
        transition_allowlist: dict[str, list[str]] | None = None,
    ) -> None:
        configured = state_dir or os.environ.get("FAKE_JIRA_STATE_DIR")
        self.state_dir = Path(configured or DEFAULT_STATE_DIR).expanduser().resolve()
        self.issues_file = Path(issues_file or DEFAULT_ISSUES_FILE).expanduser().resolve()
        self.allowed_roots = [
            Path(root).expanduser().resolve() for root in (allowed_roots or [])
        ]
        self.transition_allowlist = {
            str(project).upper(): {str(name) for name in names}
            for project, names in (transition_allowlist or {}).items()
        }
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.state_dir / "state.json"
        self.writes_path = self.state_dir / "writes.jsonl"
        self.lock_path = self.state_dir / ".lock"
        self.attachments_dir = self.state_dir / "attachments"
        self.attachments_dir.mkdir(parents=True, exist_ok=True)

    # ---------------------------------------------------------------- locking

    @contextmanager
    def _locked(self) -> Iterator[None]:
        with self.lock_path.open("a+", encoding="utf-8") as handle:
            if fcntl is not None:
                fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                if fcntl is not None:
                    fcntl.flock(handle, fcntl.LOCK_UN)

    # ------------------------------------------------------------ persistence

    @staticmethod
    def _seed_item(key: str, issue: dict[str, Any]) -> dict[str, Any]:
        item = dict(issue)
        item.setdefault("key", key)
        item.setdefault("comments", [])
        item.setdefault("attachments", [])
        return item

    def _initial_state(self) -> dict[str, Any]:
        seed = json.loads(self.issues_file.read_text(encoding="utf-8"))
        if self.state_path.exists():
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
            # Merge newly added seed tickets without touching existing comments,
            # statuses, or attachments.  This makes issues.json the durable
            # ticket catalog while state.json remains the runtime overlay.
            changed = False
            for key, issue in seed.items():
                if key in state["issues"]:
                    continue
                state["issues"][key] = self._seed_item(key, issue)
                changed = True
            if changed:
                self._write_state(state)
            return state
        state: dict[str, Any] = {
            "issues": {},
            "next_comment_id": 1000,
            "next_attachment_id": 5000,
        }
        for key, issue in seed.items():
            state["issues"][key] = self._seed_item(key, issue)
        self._write_state(state)
        return state

    def _write_state(self, state: dict[str, Any]) -> None:
        temporary = self.state_path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        temporary.replace(self.state_path)

    def _read(self) -> dict[str, Any]:
        return self._initial_state()

    def _record_write(self, tool: str, issue_key: str, **details: Any) -> None:
        line = {"tool": tool, "issue": issue_key, "at": _now(), **details}
        with self.writes_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(line, ensure_ascii=False) + "\n")

    def _issue(self, state: dict[str, Any], issue_key: str) -> dict[str, Any]:
        issue = state["issues"].get(issue_key)
        if issue is None:
            raise FakeJiraError(f"issue not found: {issue_key}")
        return issue

    def _transition(self, issue_key: str, transition_name: str) -> dict[str, Any]:
        project = issue_key.split("-", 1)[0].upper()
        allowed = self.transition_allowlist.get(project) or self.transition_allowlist.get("*")
        if not allowed:
            raise FakeJiraError(
                f"no transition allowlist configured for project {project}; "
                'set JIRA_MCP_TRANSITION_ALLOWLIST (e.g. {"DEMO": ["Resolve Issue"]})'
            )
        transitions = self.get_transitions(issue_key)
        wanted = str(transition_name).strip().casefold()
        match = next(
            (
                item
                for item in transitions
                if str(item.get("id")) == str(transition_name).strip()
                or str(item.get("name", "")).casefold() == wanted
            ),
            None,
        )
        if match is None:
            names = [item.get("name") for item in transitions]
            raise FakeJiraError(
                f"transition {transition_name!r} not available; available: {names}"
            )
        if str(match.get("name")) not in allowed and str(match.get("id")) not in allowed:
            raise FakeJiraError(
                f"transition {match.get('name')!r} is not allowlisted for {project}; "
                f"allowed: {sorted(allowed)}"
            )
        return match

    # -------------------------------------------------------------- read tools

    def get_issue(self, issue_key: str, include_comments: bool = True) -> dict[str, Any]:
        issue = self._issue(self._read(), issue_key)
        payload = {
            key: value
            for key, value in issue.items()
            if include_comments or key != "comments"
        }
        # Return a detached copy; callers must not mutate the stored state.
        return json.loads(json.dumps(payload, ensure_ascii=False))

    def search_issues(self, jql: str, max_results: int = 20) -> list[dict[str, Any]]:
        state = self._read()
        wanted = str(jql or "").strip().casefold()
        results: list[dict[str, Any]] = []
        for key, issue in state["issues"].items():
            haystack = " ".join(
                str(issue.get(field) or "")
                for field in ("key", "summary", "description", "status")
            ).casefold()
            if wanted and wanted not in haystack and key.casefold() not in wanted:
                continue
            results.append(
                {
                    "key": key,
                    "summary": issue.get("summary"),
                    "status": issue.get("status"),
                    "issue_type": issue.get("issue_type"),
                    "project": issue.get("project"),
                    "labels": issue.get("labels") or [],
                    "assignee": issue.get("assignee"),
                    "created": issue.get("created"),
                    "updated": issue.get("updated"),
                    "url": f"http://127.0.0.1:8788/browse/{key}",
                }
            )
        return results[: max(1, int(max_results))]

    def get_transitions(self, issue_key: str) -> list[dict[str, Any]]:
        self.get_issue(issue_key, include_comments=False)
        project = issue_key.split("-", 1)[0].upper()
        allowed = self.transition_allowlist.get(project) or self.transition_allowlist.get("*") or set()
        return [
            {"id": "31", "name": name, "to": {"id": "5", "name": "Resolved"}}
            for name in sorted(allowed)
        ]

    # ------------------------------------------------------------- write tools

    def add_comment(self, issue_key: str, body: str) -> dict[str, Any]:
        if not str(body).strip():
            raise FakeJiraError("comment body is empty")
        with self._locked():
            state = self._read()
            issue = self._issue(state, issue_key)
            comment_id = str(state["next_comment_id"])
            state["next_comment_id"] += 1
            comment = {
                "id": comment_id,
                "body": body,
                "author": "Sandbox Operator",
                "created": _now(),
            }
            issue.setdefault("comments", []).append(comment)
            self._write_state(state)
            self._record_write("add_comment", issue_key, comment_id=comment_id)
        return {
            "id": comment_id,
            "body": body,
            "author": comment["author"],
            "created": comment["created"],
            "url": f"http://127.0.0.1:8788/browse/{issue_key}",
        }

    def transition_issue(self, issue_key: str, transition_name: str) -> dict[str, Any]:
        match = self._transition(issue_key, transition_name)
        with self._locked():
            state = self._read()
            issue = self._issue(state, issue_key)
            issue["status"] = (match.get("to") or {}).get("name") or match.get("name")
            self._write_state(state)
            self._record_write(
                "transition_issue", issue_key, transition=match.get("name")
            )
        return {
            "issue": issue_key,
            "transition": match,
            "ok": True,
            "url": f"http://127.0.0.1:8788/browse/{issue_key}",
        }

    def upload_attachment(
        self, issue_key: str, file_path: str, filename: str | None = None
    ) -> dict[str, Any]:
        path = Path(file_path).expanduser().resolve()
        if not path.is_file():
            raise FakeJiraError(f"attachment not found: {path}")
        if self.allowed_roots and not any(
            path.is_relative_to(root) for root in self.allowed_roots
        ):
            raise FakeJiraError(f"attachment path is outside allowed roots: {path}")
        name = Path(filename or path.name).name
        with self._locked():
            state = self._read()
            issue = self._issue(state, issue_key)
            attachment_id = str(state["next_attachment_id"])
            state["next_attachment_id"] += 1
            target_dir = self.attachments_dir / issue_key
            target_dir.mkdir(parents=True, exist_ok=True)
            target = target_dir / name
            shutil.copyfile(path, target)
            attachment = {
                "id": attachment_id,
                "filename": name,
                "size": target.stat().st_size,
                "path": str(target),
            }
            issue.setdefault("attachments", []).append(attachment)
            self._write_state(state)
            self._record_write(
                "upload_attachment",
                issue_key,
                attachment_id=attachment_id,
                filename=name,
            )
        return attachment

    def upload_attachments(
        self, issue_key: str, file_paths: list[str]
    ) -> dict[str, Any]:
        uploaded: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        for path in file_paths:
            try:
                uploaded.append(self.upload_attachment(issue_key, path))
            except Exception as exc:  # noqa: BLE001 - mirror the real server
                errors.append({"path": str(path), "error": str(exc)})
        return {
            "issue": issue_key,
            "count": len(uploaded),
            "attachments": uploaded,
            "errors": errors,
        }

    def upload_attachment_base64(
        self,
        issue_key: str,
        filename: str,
        content_base64: str,
        mime_type: str | None = None,
    ) -> dict[str, Any]:
        data = base64.b64decode(content_base64)
        name = Path(filename).name
        with self._locked():
            state = self._read()
            issue = self._issue(state, issue_key)
            attachment_id = str(state["next_attachment_id"])
            state["next_attachment_id"] += 1
            target_dir = self.attachments_dir / issue_key
            target_dir.mkdir(parents=True, exist_ok=True)
            target = target_dir / name
            target.write_bytes(data)
            attachment = {
                "id": attachment_id,
                "filename": name,
                "size": len(data),
                "path": str(target),
            }
            issue.setdefault("attachments", []).append(attachment)
            self._write_state(state)
            self._record_write(
                "upload_attachment_base64",
                issue_key,
                attachment_id=attachment_id,
                filename=name,
            )
        return attachment

    def attach_screenshots(
        self, issue_key: str, file_paths: list[str], caption: str = ""
    ) -> dict[str, Any]:
        if not file_paths:
            raise FakeJiraError("file_paths is empty")
        uploaded: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        for file_path in file_paths:
            try:
                uploaded.append(self.upload_attachment(issue_key, file_path))
            except Exception as exc:  # noqa: BLE001 - mirror the real server
                errors.append({"path": str(file_path), "error": str(exc)})
        if not uploaded:
            raise FakeJiraError(f"no attachments uploaded: {errors}")
        lines = ["h3. Screenshot evidence"]
        if caption.strip():
            lines.append(caption.strip())
        for attachment in uploaded:
            name = str(attachment.get("filename") or "")
            if Path(name).suffix.lower() in IMAGE_EXTENSIONS:
                lines.append(f"!{name}!")
            else:
                lines.append(f"[^{name}]")
        comment = self.add_comment(issue_key, "\n".join(lines))
        return {
            "issue": issue_key,
            "count": len(uploaded),
            "attachments": uploaded,
            "comment": comment,
            "errors": errors,
        }
