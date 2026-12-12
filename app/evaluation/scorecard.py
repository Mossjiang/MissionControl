from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any


def load_spans(path: str | Path) -> list[dict[str, Any]]:
    span_path = Path(path)
    return [
        json.loads(line)
        for line in span_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.lower() == "true"
    return bool(value)


def _as_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _as_int(value: Any) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def compute_scorecard(path: str | Path) -> dict[str, Any]:
    spans = load_spans(path)
    attempts = [item for item in spans if item.get("name") in ("attempt", "agent.session")]
    gates = [item for item in spans if item.get("name") == "human_gate"]
    commands = [item for item in spans if item.get("name") == "run.command"]

    by_stage: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "attempts": 0,
            "accepted": 0,
            "rejected": 0,
            "cost_usd": 0.0,
            "input_tokens": 0,
            "cache_read_input_tokens": 0,
            "output_tokens": 0,
            "turns": 0,
            "duration_ms": 0.0,
            "template": None,
            "model": None,
        }
    )
    for item in attempts:
        attributes = item.get("attributes") or {}
        stage = attributes.get("stage", "unknown")
        bucket = by_stage[stage]
        bucket["attempts"] += 1
        if _as_bool(attributes.get("accepted")):
            bucket["accepted"] += 1
        else:
            bucket["rejected"] += 1
        bucket["cost_usd"] += _as_float(attributes.get("cost_usd"))
        bucket["input_tokens"] += _as_int(attributes.get("input_tokens"))
        bucket["cache_read_input_tokens"] += _as_int(
            attributes.get("cache_read_input_tokens")
        )
        bucket["output_tokens"] += _as_int(attributes.get("output_tokens"))
        bucket["turns"] += _as_int(attributes.get("turns"))
        bucket["duration_ms"] += _as_float(item.get("duration_ms"))
        if attributes.get("template"):
            bucket["template"] = attributes["template"]
        if attributes.get("model"):
            bucket["model"] = attributes["model"]

    external_scopes: list[str] = []
    for item in [*commands, *attempts, *gates]:
        attributes = item.get("attributes") or {}
        if attributes.get("external") is True or attributes.get("internal") is False:
            if item.get("name") == "run.command":
                scope = "orchestrator"
            elif item.get("name") == "human_gate":
                scope = f"gate:{attributes.get('stage', 'unknown')}"
            else:
                scope = f"attempt:{attributes.get('stage', 'unknown')}"
            external_scopes.append(scope)

    plan_gates = [item for item in gates if (item.get("attributes") or {}).get("stage") == "plan"]
    test_attempts = [
        item for item in attempts if (item.get("attributes") or {}).get("stage") == "test"
    ]
    rejected = sum(
        1 for item in attempts if not _as_bool((item.get("attributes") or {}).get("accepted"))
    )
    run_id = next(
        (
            (item.get("attributes") or {}).get("run_id")
            for item in commands
            if (item.get("attributes") or {}).get("run_id")
        ),
        None,
    )
    template = next(
        (
            (item.get("attributes") or {}).get("template")
            for item in commands
            if (item.get("attributes") or {}).get("template")
        ),
        None,
    )

    return {
        "run_id": run_id,
        "template": template,
        "attempts": len(attempts),
        "accepted": sum(
            1 for item in attempts if _as_bool((item.get("attributes") or {}).get("accepted"))
        ),
        "rejected": rejected,
        "rework": rejected,
        "retries": sum(
            1 for item in gates if (item.get("attributes") or {}).get("action") == "retry"
        ),
        "human_gate_resolutions": len(gates),
        "plan_first_pass": bool(plan_gates)
        and _as_bool((plan_gates[0].get("attributes") or {}).get("approved")),
        "test_pass": any(
            _as_bool((item.get("attributes") or {}).get("accepted")) for item in test_attempts
        ),
        "cost_usd": round(
            sum(_as_float((item.get("attributes") or {}).get("cost_usd")) for item in attempts),
            6,
        ),
        "input_tokens": sum(
            _as_int((item.get("attributes") or {}).get("input_tokens"))
            for item in attempts
        ),
        "cache_read_input_tokens": sum(
            _as_int((item.get("attributes") or {}).get("cache_read_input_tokens"))
            for item in attempts
        ),
        "output_tokens": sum(
            _as_int((item.get("attributes") or {}).get("output_tokens"))
            for item in attempts
        ),
        "turns": sum(
            _as_int((item.get("attributes") or {}).get("turns")) for item in attempts
        ),
        "duration_ms": round(
            sum(_as_float(item.get("duration_ms")) for item in attempts), 1
        ),
        "knowledge_refs": sum(
            int(_as_float((item.get("attributes") or {}).get("knowledge_refs")))
            for item in attempts
        ),
        "zero_external_calls": not external_scopes,
        "external_scopes": external_scopes,
        "by_stage": {
            stage: {
                **values,
                "cost_usd": round(values["cost_usd"], 6),
                "duration_ms": round(values["duration_ms"], 1),
            }
            for stage, values in by_stage.items()
        },
    }
