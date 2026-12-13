#!/usr/bin/env python3
"""End-to-end sandbox smoke test.

This runs DEMO-101 through the real backend and the real Claude Code agent with
the fake Jira server.  It spends model money; use ``sandbox-check`` for a free
preflight.  Start the sandbox first with ``./dev.sh sandbox``.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx
from dotenv import dotenv_values

from app.events.store import EventStore

ENV_FILE = ROOT / ".env.sandbox"
DEFAULT_BASE_URL = "http://127.0.0.1:8788"


def say(message: str) -> None:
    print(message, flush=True)


def fail(message: str) -> int:
    say(f"FAIL  {message}")
    return 1


def load_settings() -> dict[str, str]:
    values = dotenv_values(ENV_FILE) if ENV_FILE.exists() else {}
    return {key: value for key, value in values.items() if value is not None}


def count_writes(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.strip())


def new_writes(path: Path, baseline: int) -> list[dict]:
    if not path.exists():
        return []
    lines = [
        line
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return [json.loads(line) for line in lines[baseline:]]


def print_events(store: EventStore, run_id: str, limit: int = 20) -> None:
    events = store.list_events(run_id)
    say(f"--- last {min(limit, len(events))} events for {run_id} ---")
    for event in events[-limit:]:
        payload = event.payload or {}
        summary = ""
        if event.type == "gate_opened":
            summary = f"gate={payload.get('gate')}"
        elif event.type in ("session_failed", "action_failed"):
            summary = str(payload.get("reason") or payload.get("error") or "")[:300]
        elif event.type == "attempt_finished":
            summary = (
                f"accepted={payload.get('accepted')} "
                f"reason={str(payload.get('reason') or '')[:200]}"
            )
        elif event.type == "test_finished":
            summary = (
                f"accepted={payload.get('accepted')} "
                f"reason={str(payload.get('reason') or '')[:200]}"
            )
        elif event.type in ("run_stopped", "run_stop_requested"):
            summary = str(payload.get("reason") or "")[:200]
        say(f"  {event.seq:>4} {event.type:<24} stage={event.stage or '-':<10} {summary}")


def verify_artifacts(run_dir: Path) -> list[str]:
    problems: list[str] = []
    plans = sorted(run_dir.glob("artifacts/plan-*/plan.md"))
    if not plans:
        problems.append("missing plan-*/plan.md")
    elif not plans[-1].read_text(encoding="utf-8").strip():
        problems.append("plan.md is empty")

    manifests = sorted(run_dir.glob("artifacts/dev-*/manifest.json"))
    if not manifests:
        problems.append("missing dev-*/manifest.json")
    else:
        try:
            manifest = json.loads(manifests[-1].read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            problems.append(f"dev manifest is not valid JSON: {exc}")
        else:
            if not manifest.get("result_commit"):
                problems.append("dev manifest has no result_commit")

    reports = sorted(run_dir.glob("artifacts/test-*/test_report.md"))
    if not reports:
        problems.append("missing test-*/test_report.md")
    elif "overall: PASS" not in reports[-1].read_text(encoding="utf-8"):
        problems.append("test report is not PASS")
    return problems


def wait_for_gate(
    client: httpx.Client, run_id: str, *, timeout: float, interval: float
) -> tuple[str | None, dict | None]:
    deadline = time.monotonic() + timeout
    approved = False
    last_status = ""
    while time.monotonic() < deadline:
        response = client.get(f"/runs/{run_id}")
        response.raise_for_status()
        summary = response.json()
        status = summary.get("status", "unknown")
        if status != last_status:
            say(
                f"status={status} stage={summary.get('stage') or '-'} "
                f"last_event={summary.get('last_event_type')}"
            )
            last_status = status
        if status == "planned" and not approved:
            action = client.post(
                f"/runs/{run_id}/actions", json={"action": "approve"}
            )
            if action.status_code != 200:
                say(f"approve failed: HTTP {action.status_code} {action.text}")
                return status, summary
            approved = True
            say("plan approved")
        elif status in ("done", "blocked", "waiting_limit", "waiting_retry", "stopping"):
            return status, summary
        time.sleep(interval)
    return None, None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run one sandbox ticket end to end")
    parser.add_argument("--ticket", default="DEMO-101")
    parser.add_argument(
        "--template",
        help="optional template override, e.g. sandbox-self for SELF tickets",
    )
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--timeout", type=float, default=900.0)
    parser.add_argument("--interval", type=float, default=2.0)
    args = parser.parse_args(argv)

    settings = load_settings()
    runs_root = Path(settings.get("RUNS_ROOT", ROOT / "runs-sandbox"))
    fake_jira_state = Path(settings.get("FAKE_JIRA_STATE_DIR", ROOT / "sandbox" / ".state" / "fake_jira"))
    writes_path = fake_jira_state / "writes.jsonl"
    store = EventStore(runs_root / "events.sqlite")
    baseline_writes = count_writes(writes_path)

    say("This smoke test uses the real model and may spend money.")
    template_note = f" template={args.template}" if args.template else ""
    say(f"ticket={args.ticket}{template_note} backend={args.base_url}")
    with httpx.Client(base_url=args.base_url, timeout=15.0) as client:
        try:
            health = client.get("/health")
            health.raise_for_status()
        except Exception as exc:  # noqa: BLE001
            return fail(f"sandbox backend is not reachable at {args.base_url}: {exc}")

        body: dict[str, str] = {"ticket_key": args.ticket}
        if args.template:
            body["template"] = args.template
        response = client.post("/runs", json=body)
        if response.status_code != 200:
            return fail(f"start run failed: HTTP {response.status_code} {response.text}")
        run_id = response.json()["run_id"]
        say(f"run_id={run_id}")

        status, summary = wait_for_gate(
            client, run_id, timeout=args.timeout, interval=args.interval
        )
        if status is None:
            print_events(store, run_id)
            return fail(f"timed out after {args.timeout:.0f}s")
        if status in ("waiting_limit", "waiting_retry", "stopping"):
            print_events(store, run_id)
            return fail(f"run needs a human decision (status={status}); open the sandbox UI")
        if status != "done":
            print_events(store, run_id)
            return fail(f"run ended blocked (status={status})")

        run_dir = runs_root / run_id
        problems = verify_artifacts(run_dir)
        writes = [line for line in new_writes(writes_path, baseline_writes) if line.get("issue") == args.ticket]
        tools = {line.get("tool") for line in writes}
        if "add_comment" not in tools:
            problems.append("fake Jira did not receive an add_comment")
        if "transition_issue" not in tools:
            problems.append("fake Jira did not receive a transition_issue")

        scorecard_response = client.get(f"/runs/{run_id}/scorecard")
        scorecard = scorecard_response.json() if scorecard_response.status_code == 200 else {}
        if problems:
            for problem in problems:
                say(f"FAIL  {problem}")
            print_events(store, run_id)
            return 1

        say("")
        say(f"PASS  run {run_id} completed with plan/dev/test/Jira evidence")
        if scorecard.get("available"):
            say(
                "scorecard: "
                f"attempts={scorecard.get('attempts')} "
                f"rework={scorecard.get('rework')} "
                f"retries={scorecard.get('retries')} "
                f"test_pass={scorecard.get('test_pass')} "
                f"cost_usd={scorecard.get('cost_usd')} "
                f"zero_external_calls={scorecard.get('zero_external_calls')}"
            )
        else:
            say("scorecard: not available (no spans.jsonl yet)")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
