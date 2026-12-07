from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any, Protocol

from app.adapters.dsh import DshAdapter, parse_ndjson
from app.execution.attempt import AgentRunSpec, SubprocessAgentExecutor

CHAT_SYSTEM = """You are the assistant inside Jira Mission Control, a local Jira
delivery orchestrator. Answer the operator's question about the current run using
only the supplied run context. Be concise and concrete. If the context does not
contain the answer, say so and point at the artifact or Jira field the operator
should inspect instead. Answer in Chinese unless the operator writes in English.
Do not claim to have changed code, Jira, or any external system."""


class ChatService(Protocol):
    async def reply(
        self, run_id: str, message: str, context: dict[str, Any]
    ) -> dict[str, Any]: ...


class DshChatService:
    """Free-form chat backed by the internal dsh automodel, read-only sandbox."""

    def __init__(
        self,
        *,
        model: str = "Qwen/Qwen3.8-Flash-Next",
        patch_root: str | Path = "/mnt/d/agent-worktrees/chat-patches",
        sandbox: str | Path = "/mnt/d/agent-worktrees/chat-sandbox",
        executor: SubprocessAgentExecutor | None = None,
        timeout_sec: int = 300,
    ) -> None:
        self.model = model
        self.patch_root = Path(patch_root)
        self.sandbox = Path(sandbox)
        self.executor = executor or SubprocessAgentExecutor()
        self.timeout_sec = timeout_sec
        self._lock = asyncio.Lock()

    def _decision(self) -> dict[str, Any]:
        entry = {
            "agent": "dsh",
            "provider": "automodel",
            "model": self.model,
            "internal": True,
        }
        return {
            "template": "chat",
            "sensitive": True,
            "all_internal": True,
            "external_entries": [],
            "orchestrator": entry,
            "stages": {"plan": entry, "dev": entry, "test": entry},
        }

    def _prompt(self, run_id: str, message: str, context: dict[str, Any]) -> str:
        summary = context.get("summary") or {}
        turns = context.get("history") or []
        recent = context.get("events") or []
        event_lines = "\n".join(
            f"- {event.get('type')}: {json.dumps(event.get('payload') or {}, ensure_ascii=False)[:600]}"
            for event in recent[-12:]
        )
        history_lines = "\n".join(
            f"{'User' if turn.get('role') == 'user' else 'Assistant'}: {turn.get('content')}"
            for turn in turns[-8:]
        )
        return (
            f"{CHAT_SYSTEM}\n\n"
            f"Run: {run_id}\n"
            f"Status: {summary.get('status')}\n"
            f"Stage: {summary.get('stage')}\n"
            f"Template: {summary.get('template')}\n\n"
            f"Recent run events:\n{event_lines or '(none)'}\n\n"
            f"Artifacts: {json.dumps(context.get('artifacts') or {}, ensure_ascii=False)}\n\n"
            f"Conversation so far:\n{history_lines or '(new conversation)'}\n\n"
            f"User: {message}\nAssistant:"
        )

    async def reply(
        self, run_id: str, message: str, context: dict[str, Any]
    ) -> dict[str, Any]:
        started = time.monotonic()
        self.sandbox.mkdir(parents=True, exist_ok=True)
        patch_dir = self.patch_root / run_id.replace("/", "_")
        invocation = DshAdapter().build_invocation(
            self._decision(),
            "dev",
            patch_dir,
            prompt=self._prompt(run_id, message, context),
        )
        command = list(invocation.command)
        if "--permission-mode" in command:
            command[command.index("--permission-mode") + 1] = "read-only"
        log_path = patch_dir / "chat.log"
        spec = AgentRunSpec(
            command=command,
            stdin=invocation.stdin,
            env_from_dsh=invocation.env_from_dsh,
            runtime="windows-dsh",
            timeout_sec=self.timeout_sec,
        )
        async with self._lock:
            result = await asyncio.to_thread(
                self.executor.run,
                spec,
                cwd=self.sandbox,
                log_path=log_path,
            )
        parsed = parse_ndjson(result.stdout.splitlines(), stage="chat")
        text = next(
            (
                event["text"]
                for event in reversed(parsed)
                if event.get("type") == "result" and event.get("text")
            ),
            None,
        )
        return {
            "reply": text or "",
            "status": result.status,
            "exit_code": result.exit_code,
            "duration_ms": round((time.monotonic() - started) * 1000, 1),
            "model": self.model,
            "error": None
            if text
            else (result.stderr.strip() or "chat agent returned no final text")[:2000],
        }


def build_default_chat() -> ChatService | None:
    if os.environ.get("CHAT_ENABLED", "1") == "0":
        return None
    patch_root = Path(
        os.environ.get("CHAT_PATCH_ROOT", "/mnt/d/agent-worktrees/chat-patches")
    )
    return DshChatService(
        model=os.environ.get("CHAT_MODEL", "Qwen/Qwen3.8-Flash-Next"),
        patch_root=patch_root,
        sandbox=os.environ.get(
            "CHAT_SANDBOX", "/mnt/d/agent-worktrees/chat-sandbox"
        ),
    )
