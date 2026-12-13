from __future__ import annotations

import json
import os
from pathlib import Path

from app.config.loader import load_registry
from app.control.controller import JiraRunController
from app.events.store import EventBus, EventStore

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SERVER = str(ROOT / "mcp" / "jira_6_0_5_mcp" / "server.py")
DEFAULT_ENV = str(ROOT / ".env")
DEFAULT_JIRA_PYTHON = "/mnt/d/agent-worktrees/jira-mcp-venv/Scripts/python.exe"
DEFAULT_ALLOWLIST: dict[str, list[str]] = {}


def build_default_controller(
    store: EventStore, bus: EventBus
) -> JiraRunController | None:
    projects_path = Path(
        os.environ.get(
            "PROJECTS_FILE",
            str(ROOT / "projects.pilot.yaml")
            if (ROOT / "projects.pilot.yaml").exists()
            else str(ROOT / "projects.yaml"),
        )
    )
    if not projects_path.exists():
        return None
    registry = load_registry(projects_path)
    runs_root = Path(os.environ.get("RUNS_ROOT", str(ROOT / "runs")))
    jira_python = os.environ.get("JIRA_MCP_PYTHON", DEFAULT_JIRA_PYTHON)
    server = os.environ.get("JIRA_MCP_SERVER", DEFAULT_SERVER)
    env_file = os.environ.get("JIRA_MCP_ENV_FILE", DEFAULT_ENV)
    allowed_root = os.environ.get("JIRA_MCP_ALLOWED_ROOT", r"C:\agent-worktrees")
    raw_allowlist = os.environ.get("JIRA_TRANSITION_ALLOWLIST")
    allowlist = (
        json.loads(raw_allowlist) if raw_allowlist else dict(DEFAULT_ALLOWLIST)
    )

    async def jira_factory():
        from app.jira.client import JiraMCPClient

        return await JiraMCPClient.from_stdio(
            command=jira_python,
            args=[
                server,
                "--env-file",
                env_file,
                "--allowed-root",
                allowed_root,
                "--transition-allowlist",
                json.dumps(allowlist, ensure_ascii=False),
            ],
            writes_enabled=True,
            transition_allowlist=allowlist,
        )

    templates_dir = Path(
        os.environ.get("TEMPLATES_DIR", str(ROOT / "templates"))
    ).expanduser().resolve()

    return JiraRunController(
        registry=registry,
        projects_path=projects_path,
        runs_root=runs_root,
        event_store=store,
        jira_factory=jira_factory,
        templates_dir=templates_dir,
        transition_name=os.environ.get("JIRA_TRANSITION_NAME", "Resolve Issue"),
    )
