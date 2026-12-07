#!/usr/bin/env python3
"""jira-6.0.5-mcp: MCP server for Jira 6.0.5 (stdio transport)."""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from jira_service import JiraService, Settings

mcp = FastMCP("jira-6.0.5-mcp")
_service: JiraService | None = None


def configure(service: JiraService) -> None:
    global _service
    _service = service


def _svc() -> JiraService:
    if _service is None:
        raise RuntimeError("Jira MCP server is not configured")
    return _service


@mcp.tool()
def get_server_info() -> dict:
    """Return Jira base URL, version, build number, and server title."""
    return _svc().server_info()


@mcp.tool()
def search_issues(jql: str, max_results: int = 20) -> list[dict]:
    """Search Jira issues with JQL. Returns key, summary, status, type, project, assignee, dates, URL."""
    return _svc().search_issues(jql, max_results=max_results)


@mcp.tool()
def get_issue(issue_key: str, include_comments: bool = True) -> dict:
    """Get a Jira issue with description, fields, attachments, and the 10 most recent comments."""
    return _svc().get_issue(issue_key, include_comments=include_comments)


@mcp.tool()
def add_comment(issue_key: str, body: str) -> dict:
    """Add a wiki-markup comment to a Jira issue."""
    return _svc().add_comment(issue_key, body)


@mcp.tool()
def get_transitions(issue_key: str) -> list[dict]:
    """List available workflow transitions for a Jira issue."""
    return _svc().get_transitions(issue_key)


@mcp.tool()
def transition_issue(issue_key: str, transition_name: str) -> dict:
    """Execute a workflow transition by name or id. Requires a project allowlist."""
    return _svc().transition_issue(issue_key, transition_name)


@mcp.tool()
def upload_attachment(issue_key: str, file_path: str, filename: str | None = None) -> dict:
    """Upload one local file to a Jira issue. The path must be under an allowed root."""
    return _svc().upload_attachment(issue_key, file_path, filename=filename)


@mcp.tool()
def upload_attachments(issue_key: str, file_paths: list[str]) -> dict:
    """Upload multiple local files to a Jira issue; returns per-file errors if any."""
    return _svc().upload_attachments(issue_key, file_paths)


@mcp.tool()
def upload_attachment_base64(
    issue_key: str,
    filename: str,
    content_base64: str,
    mime_type: str | None = None,
) -> dict:
    """Upload an in-memory file (base64) to a Jira issue, e.g. a generated screenshot."""
    return _svc().upload_attachment_base64(issue_key, filename, content_base64, mime_type=mime_type)


@mcp.tool()
def attach_screenshots(issue_key: str, file_paths: list[str], caption: str = "") -> dict:
    """Upload screenshots/files and add a wiki comment embedding images (!name!) or linking others ([^name])."""
    return _svc().attach_screenshots(issue_key, file_paths, caption=caption)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Jira 6.0.5 MCP server (stdio)")
    ap.add_argument(
        "--env-file",
        default=os.environ.get("JIRA_ENV_FILE"),
        help="KEY=VALUE config file (default: JIRA_ENV_FILE or .env next to this script)",
    )
    ap.add_argument("--allowed-root", action="append", default=[], help="attachment root (repeatable)")
    ap.add_argument("--transition-allowlist", help="JSON object, e.g. '{\"DEMO\": [\"开始进行\"]}'")
    ap.add_argument("--insecure", action="store_true", help="skip TLS verification")
    args = ap.parse_args(argv)

    env_file = args.env_file
    if not env_file:
        default_env = Path(__file__).resolve().parent / ".env"
        if default_env.exists():
            env_file = str(default_env)

    settings = Settings.from_sources(
        env_file=env_file,
        allowed_roots=args.allowed_root,
        transition_allowlist=args.transition_allowlist,
    )
    if args.insecure:
        settings.verify_tls = False
    configure(JiraService(settings))
    print(
        f"jira-6.0.5-mcp ready: {settings.base_url} "
        f"(attachment roots: {len(settings.allowed_roots)}, transition allowlist: {sorted(settings.transition_allowlist)})",
        file=sys.stderr,
    )
    mcp.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
