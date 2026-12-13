from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from app.routing.commands import build_claude_command


@dataclass(frozen=True)
class RenderedConfig:
    settings_path: Path
    mcp_path: Path


@dataclass(frozen=True)
class AgentInvocation:
    command: list[str]
    env: dict[str, str]
    config_files: tuple[Path, ...]


class ClaudeAdapter:
    def __init__(
        self,
        settings: dict[str, Any] | None = None,
        mcp_servers: dict[str, Any] | None = None,
    ) -> None:
        self.settings = settings or {}
        self.mcp_servers = mcp_servers or {}

    def render(self, run_dir: Path) -> RenderedConfig:
        run_dir = Path(run_dir)
        run_dir.mkdir(parents=True, exist_ok=True)
        settings_path = run_dir / "claude-settings.json"
        mcp_path = run_dir / "mcp.json"
        settings_path.write_text(
            json.dumps(self.settings, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        mcp_path.write_text(
            json.dumps({"mcpServers": self.mcp_servers}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return RenderedConfig(settings_path=settings_path, mcp_path=mcp_path)

    def build_invocation(
        self,
        decision: dict[str, Any],
        stage: str,
        run_dir: Path,
        *,
        prompt: str = "<task>",
        allowed_tools: list[str] | None = None,
        tools: str | None = None,
        max_budget_usd: float | None = None,
        permission_mode: str | None = None,
        effort: str | None = None,
        bare: bool = False,
        resume_session_id: str | None = None,
        extra_dirs: list[Path] | None = None,
    ) -> AgentInvocation:
        base = build_claude_command(decision, stage, prompt=prompt)
        rendered = self.render(run_dir)
        command = list(base["command"])
        command += [
            "--settings",
            str(rendered.settings_path),
            "--mcp-config",
            str(rendered.mcp_path),
            "--strict-mcp-config",
            "--add-dir",
            str(Path(run_dir).resolve()),
        ]
        for extra_dir in extra_dirs or []:
            command += ["--add-dir", str(Path(extra_dir).resolve())]
        if resume_session_id:
            command += ["--resume", resume_session_id]
        if allowed_tools:
            command += ["--allowedTools", ",".join(allowed_tools)]
        if tools:
            command += ["--tools", tools]
        if permission_mode:
            command += ["--permission-mode", permission_mode]
        if effort:
            command += ["--effort", effort]
        if max_budget_usd is not None and max_budget_usd > 0:
            command += ["--max-budget-usd", str(max_budget_usd)]
        if bare:
            command.append("--bare")
        return AgentInvocation(
            command=command,
            env=dict(base["env"]),
            config_files=(rendered.settings_path, rendered.mcp_path),
        )


def _content_events(message: dict[str, Any], stage: str | None) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    content = (message.get("message") or {}).get("content") or []
    for block in content:
        if not isinstance(block, dict):
            continue
        block_type = block.get("type")
        if block_type == "text" and block.get("text"):
            events.append({"type": "text", "text": block["text"], "stage": stage})
        elif block_type == "tool_use":
            events.append(
                {
                    "type": "tool_use",
                    "id": block.get("id"),
                    "name": block.get("name"),
                    "input": block.get("input"),
                    "stage": stage,
                }
            )
        elif block_type == "tool_result":
            events.append(
                {
                    "type": "tool_result",
                    "tool_use_id": block.get("tool_use_id"),
                    "content": block.get("content"),
                    "is_error": block.get("is_error", False),
                    "stage": stage,
                }
            )
    return events


def parse_stream(lines: Iterable[str], stage: str | None = None) -> list[dict[str, Any]]:
    """Normalize Claude Code stream-json lines into mission-control events."""
    events: list[dict[str, Any]] = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            raw = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if not isinstance(raw, dict):
            continue
        event_type = raw.get("type")
        if event_type == "system":
            events.append(
                {
                    "type": "session_started",
                    "session_id": raw.get("session_id"),
                    "model": raw.get("model"),
                    "stage": stage,
                }
            )
        elif event_type in ("assistant", "user"):
            events.extend(_content_events(raw, stage))
        elif event_type == "result":
            events.append(
                {
                    "type": "result",
                    "subtype": raw.get("subtype"),
                    "is_error": raw.get("is_error", False),
                    "result": raw.get("result"),
                    "total_cost_usd": raw.get("total_cost_usd"),
                    "num_turns": raw.get("num_turns"),
                    "stage": stage,
                }
            )
    return events
