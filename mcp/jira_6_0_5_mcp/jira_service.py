"""Jira 6.0.5 REST service used by the MCP server.

Deliberately dependency-light: httpx for HTTP, stdlib for everything else.
"""
from __future__ import annotations

import base64
import json
import mimetypes
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

DEFAULT_EXTENSIONS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".pdf",
    ".txt",
    ".log",
    ".json",
    ".md",
}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}


class JiraError(RuntimeError):
    """Raised when Jira returns an error or a local guard rejects an operation."""


def load_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def normalize_base(base: str) -> str:
    base = base.strip().rstrip("/")
    for marker in ("/secure/", "/rest/"):
        if marker in base:
            base = base.split(marker, 1)[0]
    return base


def _parse_extensions(raw: str | None) -> set[str]:
    if not raw:
        return set(DEFAULT_EXTENSIONS)
    extensions = set()
    for item in raw.split(","):
        item = item.strip().lower()
        if not item:
            continue
        if not item.startswith("."):
            item = "." + item
        extensions.add(item)
    return extensions or set(DEFAULT_EXTENSIONS)


def _parse_allowlist(raw: str | None) -> dict[str, set[str]]:
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise JiraError(f"JIRA_MCP_TRANSITION_ALLOWLIST is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise JiraError("JIRA_MCP_TRANSITION_ALLOWLIST must be a JSON object")
    allowlist: dict[str, set[str]] = {}
    for project, transitions in data.items():
        if not isinstance(transitions, list):
            raise JiraError(f"transition allowlist for {project} must be a list")
        allowlist[str(project).upper()] = {str(item) for item in transitions}
    return allowlist


@dataclass
class Settings:
    base_url: str
    user: str
    password: str
    verify_tls: bool = True
    timeout: float = 30.0
    allowed_roots: list[Path] = field(default_factory=list)
    max_attachment_bytes: int = 10 * 1024 * 1024
    allowed_extensions: set[str] = field(default_factory=lambda: set(DEFAULT_EXTENSIONS))
    transition_allowlist: dict[str, set[str]] = field(default_factory=dict)

    @classmethod
    def from_sources(
        cls,
        env_file: str | Path | None = None,
        allowed_roots: list[str] | None = None,
        transition_allowlist: str | None = None,
    ) -> "Settings":
        values: dict[str, str] = {}
        if env_file:
            path = Path(env_file).expanduser()
            if not path.exists():
                raise JiraError(f"env file not found: {path}")
            values.update(load_env_file(path))

        for key in (
            "JIRA_BASE_URL",
            "JIRA_USER",
            "JIRA_PASSWORD",
            "JIRA_VERIFY_TLS",
            "JIRA_TIMEOUT",
            "JIRA_MCP_ALLOWED_ROOTS",
            "JIRA_MCP_MAX_ATTACHMENT_MB",
            "JIRA_MCP_ALLOWED_EXTENSIONS",
            "JIRA_MCP_TRANSITION_ALLOWLIST",
        ):
            if os.environ.get(key):
                values[key] = os.environ[key]

        base = values.get("JIRA_BASE_URL", "").strip()
        user = values.get("JIRA_USER", "").strip()
        password = values.get("JIRA_PASSWORD", "")
        missing = [name for name, value in (("JIRA_BASE_URL", base), ("JIRA_USER", user), ("JIRA_PASSWORD", password)) if not value]
        if missing:
            raise JiraError(f"missing credentials: {', '.join(missing)}")

        roots: list[Path] = []
        raw_roots = values.get("JIRA_MCP_ALLOWED_ROOTS", "")
        for item in raw_roots.split(os.pathsep):
            if item.strip():
                roots.append(Path(item).expanduser().resolve())
        for item in allowed_roots or []:
            roots.append(Path(item).expanduser().resolve())
        # de-duplicate while preserving order
        seen: set[Path] = set()
        roots = [root for root in roots if not (root in seen or seen.add(root))]

        max_mb = float(values.get("JIRA_MCP_MAX_ATTACHMENT_MB", "10") or "10")
        allowlist_raw = transition_allowlist if transition_allowlist is not None else values.get("JIRA_MCP_TRANSITION_ALLOWLIST")

        return cls(
            base_url=normalize_base(base),
            user=user,
            password=password,
            verify_tls=values.get("JIRA_VERIFY_TLS", "true").lower() not in {"0", "false", "no"},
            timeout=float(values.get("JIRA_TIMEOUT", "30") or "30"),
            allowed_roots=roots,
            max_attachment_bytes=int(max_mb * 1024 * 1024),
            allowed_extensions=_parse_extensions(values.get("JIRA_MCP_ALLOWED_EXTENSIONS")),
            transition_allowlist=_parse_allowlist(allowlist_raw),
        )


class JiraService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.client = httpx.Client(
            auth=(settings.user, settings.password),
            timeout=httpx.Timeout(settings.timeout),
            verify=settings.verify_tls,
            follow_redirects=True,
            headers={"Accept": "application/json"},
        )

    def close(self) -> None:
        self.client.close()

    def _url(self, path: str) -> str:
        return self.settings.base_url.rstrip("/") + path

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        response = self.client.request(method, self._url(path), **kwargs)
        if response.status_code >= 400:
            message = response.text[:800]
            try:
                payload = response.json()
                errors = payload.get("errorMessages") or []
                field_errors = payload.get("errors") or {}
                message = json.dumps(
                    {"errorMessages": errors, "errors": field_errors},
                    ensure_ascii=False,
                )
            except Exception:
                pass
            raise JiraError(f"{method} {path} -> HTTP {response.status_code}: {message}")
        return response

    # ---------- read ----------

    def server_info(self) -> dict[str, Any]:
        data = self._request("GET", "/rest/api/2/serverInfo").json()
        return {
            "baseUrl": data.get("baseUrl"),
            "version": data.get("version"),
            "buildNumber": data.get("buildNumber"),
            "serverTitle": data.get("serverTitle"),
        }

    def search_issues(self, jql: str, max_results: int = 20) -> list[dict[str, Any]]:
        max_results = max(1, min(int(max_results), 100))
        fields = "summary,status,issuetype,project,assignee,priority,labels,updated,created,attachment"
        data = self._request(
            "GET",
            "/rest/api/2/search",
            params={"jql": jql, "maxResults": max_results, "fields": fields},
        ).json()
        return [self._normalize_issue_summary(issue) for issue in data.get("issues", [])]

    def get_issue(self, issue_key: str, include_comments: bool = True) -> dict[str, Any]:
        fields = [
            "summary",
            "description",
            "status",
            "issuetype",
            "project",
            "assignee",
            "reporter",
            "priority",
            "labels",
            "components",
            "created",
            "updated",
            "attachment",
            "resolution",
        ]
        if include_comments:
            fields.append("comment")
        data = self._request(
            "GET",
            f"/rest/api/2/issue/{issue_key}",
            params={"fields": ",".join(fields)},
        ).json()
        return self._normalize_issue_detail(data, include_comments)

    def get_transitions(self, issue_key: str) -> list[dict[str, Any]]:
        data = self._request("GET", f"/rest/api/2/issue/{issue_key}/transitions").json()
        return [
            {
                "id": item.get("id"),
                "name": item.get("name"),
                "to": {
                    "id": (item.get("to") or {}).get("id"),
                    "name": (item.get("to") or {}).get("name"),
                },
            }
            for item in data.get("transitions", [])
        ]

    # ---------- write ----------

    def add_comment(self, issue_key: str, body: str) -> dict[str, Any]:
        if not body.strip():
            raise JiraError("comment body is empty")
        data = self._request(
            "POST",
            f"/rest/api/2/issue/{issue_key}/comment",
            json={"body": body},
        ).json()
        return {
            "id": data.get("id"),
            "body": data.get("body"),
            "author": (data.get("author") or {}).get("displayName"),
            "created": data.get("created"),
            "url": f"{self.settings.base_url}/browse/{issue_key}",
        }

    def transition_issue(self, issue_key: str, transition_name: str) -> dict[str, Any]:
        project = issue_key.split("-", 1)[0].upper()
        allowed = self.settings.transition_allowlist.get(project) or self.settings.transition_allowlist.get("*")
        if not allowed:
            raise JiraError(
                f"no transition allowlist configured for project {project}; "
                "set JIRA_MCP_TRANSITION_ALLOWLIST (e.g. {\"DEMO\": [\"开始进行\"]})"
            )
        transitions = self.get_transitions(issue_key)
        wanted = transition_name.strip().casefold()
        match = next(
            (
                item
                for item in transitions
                if str(item.get("id")) == transition_name.strip()
                or str(item.get("name", "")).casefold() == wanted
            ),
            None,
        )
        if not match:
            names = [item.get("name") for item in transitions]
            raise JiraError(f"transition {transition_name!r} not available; available: {names}")
        if str(match.get("id")) not in allowed and str(match.get("name")) not in allowed:
            raise JiraError(
                f"transition {match.get('name')!r} is not allowlisted for {project}; "
                f"allowed: {sorted(allowed)}"
            )
        self._request(
            "POST",
            f"/rest/api/2/issue/{issue_key}/transitions",
            json={"transition": {"id": str(match["id"])}},
        )
        return {
            "issue": issue_key,
            "transition": match,
            "ok": True,
            "url": f"{self.settings.base_url}/browse/{issue_key}",
        }

    # ---------- attachments ----------

    def upload_attachment(self, issue_key: str, file_path: str, filename: str | None = None) -> dict[str, Any]:
        path, name, mime, content = self._read_attachment(file_path, filename)
        response = self._upload_bytes(issue_key, name, content, mime)
        return {
            "issue": issue_key,
            "count": len(response),
            "attachments": response,
            "source": str(path),
        }

    def upload_attachment_base64(
        self,
        issue_key: str,
        filename: str,
        content_base64: str,
        mime_type: str | None = None,
    ) -> dict[str, Any]:
        name = self._sanitize_filename(filename)
        self._check_extension(name)
        try:
            content = base64.b64decode("".join(content_base64.split()), validate=False)
        except Exception as exc:
            raise JiraError(f"invalid base64 content: {exc}") from exc
        if not content:
            raise JiraError("attachment content is empty")
        if len(content) > self.settings.max_attachment_bytes:
            raise JiraError(
                f"attachment too large: {len(content)} bytes > limit {self.settings.max_attachment_bytes}"
            )
        mime = mime_type or mimetypes.guess_type(name)[0] or "application/octet-stream"
        response = self._upload_bytes(issue_key, name, content, mime)
        return {"issue": issue_key, "count": len(response), "attachments": response}

    def upload_attachments(self, issue_key: str, file_paths: list[str]) -> dict[str, Any]:
        uploaded: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        for file_path in file_paths:
            try:
                result = self.upload_attachment(issue_key, file_path)
                uploaded.extend(result["attachments"])
            except Exception as exc:  # noqa: BLE001 - report per-file failures
                errors.append({"path": str(file_path), "error": str(exc)})
        return {
            "issue": issue_key,
            "count": len(uploaded),
            "attachments": uploaded,
            "errors": errors,
        }

    def attach_screenshots(
        self,
        issue_key: str,
        file_paths: list[str],
        caption: str = "",
    ) -> dict[str, Any]:
        """Upload files and add a wiki-markup comment embedding images."""
        if not file_paths:
            raise JiraError("file_paths is empty")
        uploaded: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        for file_path in file_paths:
            try:
                result = self.upload_attachment(issue_key, file_path)
                uploaded.extend(result["attachments"])
            except Exception as exc:  # noqa: BLE001
                errors.append({"path": str(file_path), "error": str(exc)})
        if not uploaded:
            raise JiraError(f"no attachments uploaded: {errors}")

        lines = ["h3. Screenshot evidence"]
        if caption.strip():
            lines.append(caption.strip())
        for attachment in uploaded:
            name = attachment.get("filename", "")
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

    def _read_attachment(self, file_path: str, filename: str | None) -> tuple[Path, str, str, bytes]:
        path = Path(file_path).expanduser().resolve()
        if not self.settings.allowed_roots:
            raise JiraError(
                "no attachment roots configured; set JIRA_MCP_ALLOWED_ROOTS or pass --allowed-root"
            )
        if not any(path.is_relative_to(root) for root in self.settings.allowed_roots):
            raise JiraError(f"attachment path is outside allowed roots: {path}")
        if not path.is_file():
            raise JiraError(f"attachment not found: {path}")
        name = self._sanitize_filename(filename or path.name)
        self._check_extension(name)
        size = path.stat().st_size
        if size > self.settings.max_attachment_bytes:
            raise JiraError(
                f"attachment too large: {size} bytes > limit {self.settings.max_attachment_bytes}"
            )
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        return path, name, mime, path.read_bytes()

    def _sanitize_filename(self, filename: str) -> str:
        name = Path(str(filename).replace("\\", "/")).name.strip()
        name = name.replace("\x00", "")
        if not name or name in {".", ".."}:
            raise JiraError("invalid attachment filename")
        if len(name) > 255:
            raise JiraError("attachment filename too long")
        return name

    def _check_extension(self, filename: str) -> None:
        suffix = Path(filename).suffix.lower()
        if suffix not in self.settings.allowed_extensions:
            raise JiraError(
                f"attachment extension {suffix or '(none)'} is not allowed; "
                f"allowed: {sorted(self.settings.allowed_extensions)}"
            )

    def _upload_bytes(self, issue_key: str, filename: str, content: bytes, mime: str) -> list[dict[str, Any]]:
        if len(content) > self.settings.max_attachment_bytes:
            raise JiraError(
                f"attachment too large: {len(content)} bytes > limit {self.settings.max_attachment_bytes}"
            )
        # Jira 6.0.5 expects the older spelling "nocheck" (JRASERVER-34749);
        # newer versions use "no-check". Try both so the server works across 6.x.
        last_error: JiraError | None = None
        for token in ("nocheck", "no-check"):
            try:
                data = self._request(
                    "POST",
                    f"/rest/api/2/issue/{issue_key}/attachments",
                    files={"file": (filename, content, mime)},
                    headers={"X-Atlassian-Token": token},
                ).json()
                return [self._normalize_attachment(item) for item in data]
            except JiraError as exc:
                last_error = exc
                if "XSRF" not in str(exc) and "404" not in str(exc):
                    raise
        raise JiraError(f"attachment upload failed with both XSRF token variants: {last_error}")

    # ---------- normalization ----------

    def _normalize_issue_summary(self, issue: dict[str, Any]) -> dict[str, Any]:
        fields = issue.get("fields") or {}
        status = fields.get("status") or {}
        issue_type = fields.get("issuetype") or {}
        project = fields.get("project") or {}
        assignee = fields.get("assignee") or {}
        return {
            "key": issue.get("key"),
            "id": issue.get("id"),
            "summary": fields.get("summary"),
            "status": status.get("name"),
            "issue_type": issue_type.get("name"),
            "project": {"key": project.get("key"), "name": project.get("name")},
            "assignee": assignee.get("displayName"),
            "created": fields.get("created"),
            "updated": fields.get("updated"),
            "url": f"{self.settings.base_url}/browse/{issue.get('key')}",
        }

    def _normalize_issue_detail(self, issue: dict[str, Any], include_comments: bool) -> dict[str, Any]:
        fields = issue.get("fields") or {}
        summary = self._normalize_issue_summary(issue)
        summary.update(
            {
                "description": fields.get("description"),
                "reporter": (fields.get("reporter") or {}).get("displayName"),
                "priority": (fields.get("priority") or {}).get("name"),
                "labels": fields.get("labels") or [],
                "components": [item.get("name") for item in fields.get("components") or []],
                "resolution": (fields.get("resolution") or {}).get("name"),
                "attachments": [self._normalize_attachment(item) for item in fields.get("attachment") or []],
            }
        )
        if include_comments:
            comments = ((fields.get("comment") or {}).get("comments")) or []
            recent = comments[-10:]
            summary["comments"] = [
                {
                    "id": item.get("id"),
                    "author": (item.get("author") or {}).get("displayName"),
                    "body": item.get("body"),
                    "created": item.get("created"),
                }
                for item in recent
            ]
        return summary

    def _normalize_attachment(self, item: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": item.get("id"),
            "filename": item.get("filename"),
            "size": item.get("size"),
            "mime_type": item.get("mimeType"),
            "created": item.get("created"),
            "author": (item.get("author") or {}).get("displayName"),
            "content": item.get("content"),
        }
