"""Incrementally count agent turns and tool calls from a JSONL event stream.

The agent CLIs emit newline-delimited JSON while a prompt is running.  A USD
budget only stops the process once the money is gone, often after the useful
work has already been abandoned mid-edit.  Counting ``tool_use`` blocks as the
stream arrives lets the executor stop at a deterministic tool-call limit and
keep the attempt recoverable.

Both agent formats are recognized:

- Claude Code ``stream-json``: ``{"type": "assistant", "message": {...}}``
  events carry ``tool_use`` content blocks; ``{"type": "result"}`` carries the
  authoritative cost, turn count, and terminal reason.
- dsh NDJSON: best-effort ``tool``/``tool_call``/``tool_use`` events, falling
  back to Claude-shaped assistant messages when present.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

_DSH_TOOL_EVENT_TYPES = {"tool", "tool_call", "tool_use", "tool-call"}
_MAX_SUMMARY_CHARS = 20_000


def _summary_text(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return value[:_MAX_SUMMARY_CHARS]


@dataclass(frozen=True)
class AgentStreamStats:
    """Counters and usage observed in one agent stream."""

    turns: int = 0
    tool_calls: int = 0
    tool_names: dict[str, int] = field(default_factory=dict)
    terminal_reason: str | None = None
    result_turns: int | None = None
    cost_usd: float | None = None
    input_tokens: int = 0
    cache_read_input_tokens: int = 0
    output_tokens: int = 0
    duration_ms: int | None = None
    session_id: str | None = None
    last_agent_text: str | None = None
    last_write_content: str | None = None


class StreamCounter:
    """Count turns/tool calls and report when a configured cap is reached."""

    def __init__(
        self,
        *,
        max_turns: int | None = None,
        max_tool_calls: int | None = None,
    ) -> None:
        self.max_turns = max_turns
        self.max_tool_calls = max_tool_calls
        self._turns = 0
        self._tool_calls = 0
        self._tool_names: dict[str, int] = {}
        self._terminal_reason: str | None = None
        self._result_turns: int | None = None
        self._cost_usd: float | None = None
        self._input_tokens = 0
        self._cache_read_input_tokens = 0
        self._output_tokens = 0
        self._duration_ms: int | None = None
        self._session_id: str | None = None
        self._last_agent_text: str | None = None
        self._last_write_content: str | None = None
        self._seen_messages: set[str] = set()
        self._seen_tools: set[str] = set()

    @property
    def turns(self) -> int:
        return self._turns

    @property
    def tool_calls(self) -> int:
        return self._tool_calls

    @property
    def stats(self) -> AgentStreamStats:
        return AgentStreamStats(
            turns=self._turns,
            tool_calls=self._tool_calls,
            tool_names=dict(self._tool_names),
            terminal_reason=self._terminal_reason,
            result_turns=self._result_turns,
            cost_usd=self._cost_usd,
            input_tokens=self._input_tokens,
            cache_read_input_tokens=self._cache_read_input_tokens,
            output_tokens=self._output_tokens,
            duration_ms=self._duration_ms,
            session_id=self._session_id,
            last_agent_text=self._last_agent_text,
            last_write_content=self._last_write_content,
        )

    @property
    def exceeded(self) -> str | None:
        """Return the cap name once the stream reached it, else ``None``."""
        if (
            self.max_tool_calls is not None
            and self.max_tool_calls > 0
            and self._tool_calls >= self.max_tool_calls
        ):
            return "max_tool_calls"
        if (
            self.max_turns is not None
            and self.max_turns > 0
            and self._turns >= self.max_turns
        ):
            return "max_turns"
        return None

    def feed_line(self, line: str) -> str | None:
        """Consume one stream line and return the cap name if now exceeded."""
        stripped = line.strip()
        if not stripped:
            return None
        try:
            raw = json.loads(stripped)
        except json.JSONDecodeError:
            return None
        if not isinstance(raw, dict):
            return None

        event_type = raw.get("type")
        if event_type == "assistant":
            self._feed_assistant(raw)
        elif event_type in ("system", "session"):
            self._feed_session(raw)
        elif event_type in ("result", "final"):
            # Claude emits ``result``; dsh emits ``final``.  Both carry usage.
            self._feed_result(raw)
        elif event_type in _DSH_TOOL_EVENT_TYPES:
            self._record_tool(raw)
        return self.exceeded

    def _feed_session(self, raw: dict[str, Any]) -> None:
        session_id = raw.get("session_id") or raw.get("id")
        if isinstance(session_id, str) and session_id:
            self._session_id = session_id

    def _feed_assistant(self, raw: dict[str, Any]) -> None:
        session_id = raw.get("session_id")
        if isinstance(session_id, str) and session_id:
            self._session_id = session_id
        message = raw.get("message") or {}
        message_id = message.get("id") or raw.get("id")
        if isinstance(message_id, str) and message_id:
            # stream-json emits repeated snapshots of the same assistant
            # message; count each message once.
            if message_id not in self._seen_messages:
                self._seen_messages.add(message_id)
                self._turns += 1
        else:
            self._turns += 1
        for block in message.get("content") or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text":
                text = _summary_text(block.get("text"))
                if text:
                    self._last_agent_text = text
            elif block.get("type") == "tool_use":
                self._record_tool(block)
                if block.get("name") == "Write":
                    content = _summary_text((block.get("input") or {}).get("content"))
                    if content:
                        self._last_write_content = content

    def _feed_result(self, raw: dict[str, Any]) -> None:
        session_id = raw.get("session_id")
        if isinstance(session_id, str) and session_id:
            self._session_id = session_id
        text = _summary_text(
            raw.get("result") or raw.get("text") or raw.get("final_text")
        )
        if text:
            self._last_agent_text = text
        reason = raw.get("terminal_reason") or raw.get("subtype")
        if reason:
            self._terminal_reason = str(reason)
        result_turns = raw.get("num_turns")
        if isinstance(result_turns, int) and not isinstance(result_turns, bool):
            self._result_turns = result_turns
        cost = raw.get("total_cost_usd")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool):
            self._cost_usd = float(cost)
        duration = raw.get("duration_ms")
        if isinstance(duration, int) and not isinstance(duration, bool):
            self._duration_ms = duration
        usage = raw.get("usage")
        if isinstance(usage, dict):
            self._input_tokens = self._usage_int(usage, "input_tokens")
            self._cache_read_input_tokens = self._usage_int(
                usage, "cache_read_input_tokens"
            )
            self._output_tokens = self._usage_int(usage, "output_tokens")

    @staticmethod
    def _usage_int(usage: dict[str, Any], key: str) -> int:
        value = usage.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        return 0

    def _record_tool(self, raw: dict[str, Any]) -> None:
        tool_id = (
            raw.get("id")
            or raw.get("tool_use_id")
            or raw.get("tool_call_id")
            or raw.get("call_id")
        )
        if isinstance(tool_id, str) and tool_id:
            if tool_id in self._seen_tools:
                return
            self._seen_tools.add(tool_id)
        self._tool_calls += 1
        name = raw.get("name") or raw.get("tool") or raw.get("tool_name")
        if isinstance(name, str) and name:
            self._tool_names[name] = self._tool_names.get(name, 0) + 1
