#!/usr/bin/env python3
"""Compact triage report for one Jira Mission Control run.

Reads run events, attempt logs, prompt metadata, and artifacts without dumping
large logs into an agent context.

Usage:
    python analyze_run.py runs/<run-id>
    python analyze_run.py runs/<run-id> --json
    python analyze_run.py runs/<run-id> --events path/to/events.sqlite --top 3
"""

from __future__ import annotations

import argparse
import collections
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any


def _payload(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def load_events(run_dir: Path, events_path: Path | None) -> list[dict[str, Any]]:
    path = events_path or (run_dir.parent / "events.sqlite")
    if not path.exists():
        return []
    try:
        connection = sqlite3.connect(
            f"file:{path}?mode=ro", uri=True, timeout=2
        )
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            "SELECT seq, type, stage, attempt_id, payload, created_at "
            "FROM events WHERE run_id = ? ORDER BY seq",
            (run_dir.name,),
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        try:
            connection.close()
        except Exception:
            pass
    return [
        {
            "seq": row["seq"],
            "type": row["type"],
            "stage": row["stage"],
            "attempt_id": row["attempt_id"],
            "created_at": row["created_at"],
            "payload": _payload(row["payload"]),
        }
        for row in rows
    ]


def _content_size(content: Any) -> int:
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        total = 0
        for item in content:
            if isinstance(item, dict):
                total += len(str(item.get("text", "")))
            else:
                total += len(str(item))
        return total
    return len(str(content))


def parse_agent_log(path: Path) -> dict[str, Any]:
    result: dict[str, Any] | None = None
    tool_counts: collections.Counter[str] = collections.Counter()
    tool_results: collections.Counter[str] = collections.Counter()
    largest_results: list[tuple[int, str]] = []
    tool_by_id: dict[str, str] = {}
    assistant_usage: dict[str, dict[str, Any]] = {}
    tool_call_index = 0
    first_edit_index: int | None = None
    first_edit_time: str | None = None
    last_edit_index: int | None = None
    last_edit_time: str | None = None
    seen_tools: set[str] = set()

    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue

            event_type = event.get("type")
            if event_type == "result":
                result = event
                continue

            if event_type == "assistant":
                message = event.get("message") or {}
                message_id = message.get("id") or event.get("uuid")
                usage = message.get("usage") or {}
                if message_id and message_id not in assistant_usage:
                    assistant_usage[message_id] = {
                        "timestamp": event.get("timestamp"),
                        "input": usage.get("input_tokens", 0) or 0,
                        "cache": usage.get("cache_read_input_tokens", 0) or 0,
                        "output": usage.get("output_tokens", 0) or 0,
                    }
                for block in message.get("content") or []:
                    if not isinstance(block, dict) or block.get("type") != "tool_use":
                        continue
                    tool_id = block.get("id")
                    if tool_id and tool_id in seen_tools:
                        continue
                    if tool_id:
                        seen_tools.add(tool_id)
                    tool_call_index += 1
                    name = block.get("name") or "unknown"
                    tool_counts[name] += 1
                    if tool_id:
                        tool_by_id[tool_id] = name
                    if name == "Edit":
                        if first_edit_index is None:
                            first_edit_index = tool_call_index
                            first_edit_time = event.get("timestamp")
                        last_edit_index = tool_call_index
                        last_edit_time = event.get("timestamp")

            elif event_type == "user":
                message = event.get("message") or {}
                for block in message.get("content") or []:
                    if not isinstance(block, dict) or block.get("type") != "tool_result":
                        continue
                    tool_id = block.get("tool_use_id")
                    name = tool_by_id.get(tool_id, "unknown")
                    size = _content_size(block.get("content"))
                    tool_result = event.get("tool_use_result") or {}
                    if isinstance(tool_result, dict):
                        size = max(
                            size,
                            len(str(tool_result.get("stdout") or ""))
                            + len(str(tool_result.get("stderr") or "")),
                        )
                    tool_results[name] += size
                    largest_results.append((size, name))

    result_usage = (result or {}).get("usage") or {}
    usage = {
        "input_tokens": result_usage.get("input_tokens", 0) or 0,
        "cache_read_input_tokens": result_usage.get(
            "cache_read_input_tokens", 0
        )
        or 0,
        "output_tokens": result_usage.get("output_tokens", 0) or 0,
        "thinking_tokens": (result_usage.get("output_tokens_details") or {}).get(
            "thinking_tokens", 0
        )
        or 0,
    }
    if not any(usage.values()):
        for item in assistant_usage.values():
            usage["input_tokens"] += item["input"]
            usage["cache_read_input_tokens"] += item["cache"]
            usage["output_tokens"] += item["output"]

    assistant_rows = sorted(
        assistant_usage.values(),
        key=lambda item: item.get("timestamp") or "",
    )
    post_edit = [
        item
        for item in assistant_rows
        if last_edit_time
        and item.get("timestamp")
        and item["timestamp"] >= last_edit_time
    ]
    post_edit_prompt = sum(
        item["input"] + item["cache"] for item in post_edit
    )
    all_prompt = sum(item["input"] + item["cache"] for item in assistant_rows)

    return {
        "result": result,
        "terminal": (result or {}).get("terminal_reason"),
        "subtype": (result or {}).get("subtype"),
        "is_error": (result or {}).get("is_error"),
        "cost_usd": (result or {}).get("total_cost_usd"),
        "turns": (result or {}).get("num_turns"),
        "duration_ms": (result or {}).get("duration_ms"),
        "usage": usage,
        "tool_counts": dict(tool_counts),
        "tool_results_chars": dict(tool_results),
        "largest_results": [
            {"tool": name, "chars": size}
            for size, name in sorted(largest_results, reverse=True)[:10]
        ],
        "first_edit_index": first_edit_index,
        "first_edit_time": first_edit_time,
        "last_edit_index": last_edit_index,
        "last_edit_time": last_edit_time,
        "post_edit_requests": len(post_edit),
        "post_edit_prompt_tokens": post_edit_prompt,
        "all_prompt_tokens": all_prompt,
        "model_calls": len(assistant_rows),
    }


def _attempt_reason(events: list[dict[str, Any]], attempt_id: str) -> str | None:
    for event in reversed(events):
        if event.get("type") == "attempt_finished" and (
            event.get("attempt_id") == attempt_id
            or event["payload"].get("attempt_id") == attempt_id
        ):
            return event["payload"].get("reason")
    return None


def classify(
    result: dict[str, Any],
    reason: str | None,
    artifact_dir: Path,
) -> list[str]:
    classes: list[str] = []
    if result.get("terminal") == "budget_exhausted" or result.get("subtype") == "error_max_budget_usd":
        classes.append("budget_exhausted")
    elif result.get("is_error"):
        classes.append("agent_error")
    if reason:
        if "exit 143" in reason or "terminated" in reason.lower():
            classes.append("stopped")
        if "missing manifest" in reason:
            classes.append("missing_manifest")
        if "dirty worktree" in reason:
            classes.append("dirty_worktree")
    if not result.get("result") and not classes:
        classes.append("stopped_or_incomplete")
    if not (artifact_dir / "manifest.json").exists() and "missing_manifest" not in classes:
        if "plan" in artifact_dir.name or "dev" in artifact_dir.name:
            classes.append("missing_manifest")
    if not classes and result.get("result") and not result.get("is_error"):
        classes.append("ok")
    return list(dict.fromkeys(classes))


def build_attempts(run_dir: Path, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    attempts: list[dict[str, Any]] = []
    artifacts = run_dir / "artifacts"
    if not artifacts.exists():
        return attempts
    for artifact_dir in sorted(
        (path for path in artifacts.iterdir() if path.is_dir()),
        key=lambda path: path.stat().st_mtime,
    ):
        prompt_meta: dict[str, Any] = {}
        prompt_path = artifact_dir / "prompt.json"
        if prompt_path.exists():
            try:
                prompt_meta = json.loads(prompt_path.read_text(encoding="utf-8"))
            except Exception:
                prompt_meta = {}
        log_path = artifact_dir / "agent.log"
        parsed = (
            parse_agent_log(log_path)
            if log_path.exists()
            else {
                "result": None,
                "tool_counts": {},
                "usage": {},
                "cost_usd": None,
                "turns": None,
            }
        )
        reason = _attempt_reason(events, artifact_dir.name)
        classes = classify(parsed, reason, artifact_dir)
        attempts.append(
            {
                "attempt": artifact_dir.name,
                "stage": prompt_meta.get("stage")
                or artifact_dir.name.split("-", 1)[0],
                "model": prompt_meta.get("model"),
                "prompt_chars": prompt_meta.get("prompt_chars"),
                "knowledge_refs": prompt_meta.get("knowledge_refs"),
                "reason": reason,
                "classes": classes,
                "has_manifest": (artifact_dir / "manifest.json").exists(),
                "has_plan": (artifact_dir / "plan.md").exists(),
                "has_diff_summary": (artifact_dir / "diff_summary.md").exists(),
                **{
                    key: parsed.get(key)
                    for key in (
                        "cost_usd",
                        "turns",
                        "duration_ms",
                        "usage",
                        "tool_counts",
                        "tool_results_chars",
                        "largest_results",
                        "first_edit_index",
                        "first_edit_time",
                        "last_edit_index",
                        "last_edit_time",
                        "post_edit_requests",
                        "post_edit_prompt_tokens",
                        "all_prompt_tokens",
                        "model_calls",
                        "terminal",
                        "subtype",
                        "is_error",
                    )
                },
            }
        )
    return attempts


def format_int(value: Any) -> str:
    if value is None:
        return "-"
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return str(value)


def render_markdown(run_dir: Path, events: list[dict[str, Any]], attempts: list[dict[str, Any]], top: int) -> str:
    last = events[-1] if events else None
    gates = [
        event
        for event in events
        if event.get("type") in ("gate_opened", "gate_resolved")
    ]
    lines: list[str] = [f"# Run Triage: `{run_dir.name}`", ""]
    if last:
        lines.append(
            f"- Last event: `{last['type']}`"
            f" stage=`{last.get('stage') or '-'}`"
            f" at `{last.get('created_at') or '-'}`"
        )
    else:
        lines.append("- Events: not found (run may be only artifacts)")
    if gates:
        for gate in gates:
            payload = gate.get("payload") or {}
            lines.append(
                f"- Gate `{gate['type']}`: "
                f"gate=`{payload.get('gate') or '-'}` "
                f"stage=`{payload.get('stage') or gate.get('stage') or '-'}` "
                f"action=`{payload.get('action') or '-'}` "
                f"reason=`{str(payload.get('reason') or '-')[:160]}`"
            )
    lines += ["", "## Attempts", ""]
    lines.append("| attempt | stage | classes | cost | turns | tools | first edit | post-edit prompt |")
    lines.append("|---|---|---|---:|---:|---|---:|---:|")
    for attempt in attempts:
        tools = ", ".join(
            f"{name}:{count}"
            for name, count in sorted(
                (attempt.get("tool_counts") or {}).items(),
                key=lambda item: -item[1],
            )[:4]
        )
        lines.append(
            "| `{attempt}` | {stage} | {classes} | {cost} | {turns} | {tools} | {edit} | {post} |".format(
                attempt=attempt["attempt"],
                stage=attempt["stage"],
                classes=", ".join(attempt.get("classes") or []) or "-",
                cost=(
                    f"${attempt['cost_usd']:.2f}"
                    if attempt.get("cost_usd") is not None
                    else "-"
                ),
                turns=format_int(attempt.get("turns")),
                tools=tools or "-",
                edit=(
                    format_int(attempt.get("first_edit_index"))
                    if attempt.get("first_edit_index")
                    else "-"
                ),
                post=format_int(attempt.get("post_edit_prompt_tokens")),
            )
        )

    for attempt in attempts:
        lines += ["", f"### `{attempt['attempt']}`", ""]
        lines.append(f"- Stage: `{attempt.get('stage')}`")
        lines.append(f"- Classes: `{', '.join(attempt.get('classes') or []) or '-'}`")
        lines.append(f"- Reason: {str(attempt.get('reason') or '-')[:500]}")
        if attempt.get("model"):
            lines.append(
                f"- Model: `{attempt['model']}`; prompt chars: {format_int(attempt.get('prompt_chars'))}; "
                f"knowledge refs: {format_int(attempt.get('knowledge_refs'))}"
            )
        usage = attempt.get("usage") or {}
        lines.append(
            "- Usage: input={input}, cache_read={cache}, output={output}, thinking={thinking}".format(
                input=format_int(usage.get("input_tokens")),
                cache=format_int(usage.get("cache_read_input_tokens")),
                output=format_int(usage.get("output_tokens")),
                thinking=format_int(usage.get("thinking_tokens")),
            )
        )
        if attempt.get("turns") is not None:
            lines.append(
                f"- Turns: {format_int(attempt.get('turns'))}; duration: {format_int(attempt.get('duration_ms'))} ms"
            )
        if attempt.get("tool_counts"):
            lines.append(
                "- Tools: "
                + ", ".join(
                    f"{name}={count}"
                    for name, count in sorted(
                        attempt["tool_counts"].items(),
                        key=lambda item: -item[1],
                    )
                )
            )
        if attempt.get("first_edit_index"):
            lines.append(
                f"- Edits: first call {attempt['first_edit_index']} at {attempt.get('first_edit_time') or '-'}; "
                f"last call {format_int(attempt.get('last_edit_index'))} at {attempt.get('last_edit_time') or '-'}"
            )
            lines.append(
                f"- Post-edit (after last Edit): {format_int(attempt.get('post_edit_requests'))} model requests, "
                f"{format_int(attempt.get('post_edit_prompt_tokens'))} prompt tokens "
                f"(all: {format_int(attempt.get('all_prompt_tokens'))})"
            )
        largest = (attempt.get("largest_results") or [])[:top]
        if largest:
            lines.append(
                "- Largest tool results: "
                + ", ".join(
                    f"{item['tool']}={format_int(item['chars'])} chars"
                    for item in largest
                )
            )
        lines.append(
            "- Artifacts: manifest={manifest}, plan.md={plan}, diff_summary={diff}".format(
                manifest="yes" if attempt.get("has_manifest") else "no",
                plan="yes" if attempt.get("has_plan") else "no",
                diff="yes" if attempt.get("has_diff_summary") else "no",
            )
        )

    lines += ["", "## Recent events", ""]
    for event in events[-12:]:
        payload = event.get("payload") or {}
        detail = payload.get("reason") or payload.get("action") or payload.get("gate") or ""
        lines.append(
            f"- `{event['seq']}` `{event['type']}` stage=`{event.get('stage') or '-'}` {str(detail)[:180]}"
        )

    lines += [
        "",
        "## Next step",
        "",
        "Confirm the primary failure class from `references/failure-taxonomy.md` before retrying or editing code.",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", help="runs/<run-id> directory")
    parser.add_argument(
        "--events",
        type=Path,
        help="events.sqlite path (default: sibling of run dir)",
    )
    parser.add_argument("--json", action="store_true", help="emit JSON")
    parser.add_argument("--top", type=int, default=5, help="largest tool results to show")
    args = parser.parse_args(argv)

    run_dir = Path(args.run_dir).expanduser().resolve()
    if not run_dir.is_dir():
        print(f"error: run directory not found: {run_dir}", file=sys.stderr)
        return 2

    events = load_events(run_dir, args.events)
    attempts = build_attempts(run_dir, events)
    if args.json:
        print(
            json.dumps(
                {
                    "run_id": run_dir.name,
                    "run_dir": str(run_dir),
                    "events": events,
                    "attempts": attempts,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(render_markdown(run_dir, events, attempts, max(0, args.top)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
