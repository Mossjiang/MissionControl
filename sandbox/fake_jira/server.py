#!/usr/bin/env python3
"""Fake Jira 6.0.5 MCP server for the Jira Mission Control sandbox.

It mirrors the tool names and response shapes used by
``mcp/jira_6_0_5_mcp/server.py``, but persists state locally instead of
contacting Jira.  The process is launched by ``JiraMCPClient.from_stdio`` with
the same ``--env-file`` / ``--allowed-root`` / ``--transition-allowlist``
arguments as the real server.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from mcp.server.fastmcp import FastMCP

try:  # python-dotenv ships with uvicorn's standard extras
    from dotenv import dotenv_values
except ImportError:  # pragma: no cover - only when the venv is incomplete
    dotenv_values = None  # type: ignore[assignment]

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sandbox.fake_jira.store import DEFAULT_STATE_DIR, FakeJiraStore

mcp = FastMCP("fake-jira-6.0.5-sandbox", log_level="WARNING")
_store: FakeJiraStore | None = None


def configure(store: FakeJiraStore) -> None:
    global _store
    _store = store


def _svc() -> FakeJiraStore:
    if _store is None:
        raise RuntimeError("fake Jira server is not configured")
    return _store


def _state_dir_from_env_file(path: str | None) -> Path | None:
    if not path or dotenv_values is None:
        return None
    values = dotenv_values(path)
    configured = values.get("FAKE_JIRA_STATE_DIR")
    return Path(configured) if configured else None


def _parse_allowlist(raw: str | None) -> dict[str, list[str]]:
    if not raw:
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise SystemExit("--transition-allowlist must be a JSON object")
    return {
        str(project).upper(): [str(name) for name in names]
        for project, names in data.items()
    }


@mcp.tool()
def get_server_info() -> dict:
    """Return fake Jira base URL, version, and server title."""
    return {
        "base_url": "http://127.0.0.1:8788",
        "version": "6.0.5",
        "build_number": "sandbox",
        "server_title": "Fake Jira Sandbox",
    }


@mcp.tool()
def search_issues(jql: str, max_results: int = 20) -> list[dict]:
    """Search sandbox issues with a simple substring/JQL match."""
    return _svc().search_issues(jql, max_results=max_results)


@mcp.tool()
def get_issue(issue_key: str, include_comments: bool = True) -> dict:
    """Get a sandbox issue with description, labels, comments, and attachments."""
    return _svc().get_issue(issue_key, include_comments=include_comments)


@mcp.tool()
def add_comment(issue_key: str, body: str) -> dict:
    """Append a comment to a sandbox issue."""
    return _svc().add_comment(issue_key, body)


@mcp.tool()
def get_transitions(issue_key: str) -> list[dict]:
    """List transitions allowed by the sandbox allowlist."""
    return _svc().get_transitions(issue_key)


@mcp.tool()
def transition_issue(issue_key: str, transition_name: str) -> dict:
    """Execute an allowlisted transition against the sandbox issue."""
    return _svc().transition_issue(issue_key, transition_name)


@mcp.tool()
def upload_attachment(
    issue_key: str, file_path: str, filename: str | None = None
) -> dict:
    """Copy a local file into the sandbox attachment store."""
    return _svc().upload_attachment(issue_key, file_path, filename=filename)


@mcp.tool()
def upload_attachments(issue_key: str, file_paths: list[str]) -> dict:
    """Upload multiple local files into the sandbox attachment store."""
    return _svc().upload_attachments(issue_key, file_paths)


@mcp.tool()
def upload_attachment_base64(
    issue_key: str,
    filename: str,
    content_base64: str,
    mime_type: str | None = None,
) -> dict:
    """Store an in-memory file in the sandbox attachment store."""
    return _svc().upload_attachment_base64(
        issue_key, filename, content_base64, mime_type=mime_type
    )


@mcp.tool()
def attach_screenshots(
    issue_key: str, file_paths: list[str], caption: str = ""
) -> dict:
    """Upload files and add a wiki-markup comment embedding images."""
    return _svc().attach_screenshots(issue_key, file_paths, caption=caption)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Fake Jira 6.0.5 MCP server (sandbox stdio)"
    )
    parser.add_argument(
        "--env-file",
        default=os.environ.get("JIRA_ENV_FILE"),
        help="KEY=VALUE file used to discover FAKE_JIRA_STATE_DIR",
    )
    parser.add_argument(
        "--allowed-root",
        action="append",
        default=[],
        help="attachment root (repeatable)",
    )
    parser.add_argument(
        "--transition-allowlist",
        help='JSON object, e.g. \'{"DEMO": ["Resolve Issue"]}\'',
    )
    parser.add_argument("--state-dir", help="override the sandbox state directory")
    parser.add_argument("--insecure", action="store_true", help="accepted for compatibility")
    args = parser.parse_args(argv)

    allowlist = _parse_allowlist(args.transition_allowlist)
    state_dir = (
        Path(args.state_dir)
        if args.state_dir
        else _state_dir_from_env_file(args.env_file)
        or Path(os.environ.get("FAKE_JIRA_STATE_DIR", DEFAULT_STATE_DIR))
    )
    store = FakeJiraStore(
        state_dir,
        allowed_roots=args.allowed_root,
        transition_allowlist=allowlist,
    )
    configure(store)
    print(
        f"fake-jira sandbox ready: {store.state_dir} "
        f"(allowlist: {sorted(allowlist)})",
        file=sys.stderr,
    )
    mcp.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
