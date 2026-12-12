import json
from pathlib import Path

from app.evaluation.scorecard import compute_scorecard
from app.evaluation.tracing import setup_tracing, shutdown_tracing, span


def write_spans(path: Path, spans: list[dict]) -> None:
    path.write_text(
        "\n".join(json.dumps(span, ensure_ascii=False) for span in spans) + "\n",
        encoding="utf-8",
    )


def sample_spans() -> list[dict]:
    return [
        {
            "name": "run.command",
            "attributes": {"run_id": "run-1", "template": "security", "internal": True},
            "duration_ms": 10,
        },
        {
            "name": "attempt",
            "attributes": {
                "stage": "plan",
                "accepted": True,
                "template": "security",
                "model": "internal-claude",
                "internal": True,
                "cost_usd": 0.01,
                "input_tokens": 1000,
                "cache_read_input_tokens": 5000,
                "output_tokens": 100,
                "turns": 5,
            },
            "duration_ms": 100,
        },
        {
            "name": "attempt",
            "attributes": {
                "stage": "dev",
                "accepted": False,
                "template": "security",
                "model": "Qwen/Qwen3.8-Flash-Next",
                "internal": True,
                "cost_usd": 0.02,
                "input_tokens": 2000,
                "cache_read_input_tokens": 6000,
                "output_tokens": 200,
                "turns": 10,
            },
            "duration_ms": 200,
        },
        {
            "name": "human_gate",
            "attributes": {"stage": "plan", "approved": True, "internal": True},
            "duration_ms": 5,
        },
        {
            "name": "human_gate",
            "attributes": {"stage": "dev", "action": "retry", "internal": True},
            "duration_ms": 5,
        },
        {
            "name": "attempt",
            "attributes": {
                "stage": "dev",
                "accepted": True,
                "template": "security",
                "model": "Qwen/Qwen3.8-Flash-Next",
                "internal": True,
                "cost_usd": 0.03,
                "input_tokens": 2000,
                "cache_read_input_tokens": 8000,
                "output_tokens": 300,
                "turns": 12,
            },
            "duration_ms": 300,
        },
        {
            "name": "attempt",
            "attributes": {
                "stage": "test",
                "accepted": True,
                "template": "security",
                "model": "internal-claude",
                "internal": True,
                "cost_usd": 0.01,
            },
            "duration_ms": 50,
        },
    ]


def test_scorecard_computes_attempts_gates_cost(tmp_path: Path) -> None:
    path = tmp_path / "spans.jsonl"
    write_spans(path, sample_spans())

    card = compute_scorecard(path)

    assert card["run_id"] == "run-1"
    assert card["attempts"] == 4
    assert card["accepted"] == 3
    assert card["rejected"] == 1
    assert card["rework"] == 1
    assert card["retries"] == 1
    assert card["human_gate_resolutions"] == 2
    assert card["plan_first_pass"] is True
    assert card["test_pass"] is True
    assert card["cost_usd"] == 0.07
    assert card["input_tokens"] == 5000
    assert card["cache_read_input_tokens"] == 19000
    assert card["output_tokens"] == 600
    assert card["turns"] == 27
    assert card["by_stage"]["dev"]["attempts"] == 2
    assert card["by_stage"]["dev"]["template"] == "security"
    assert card["by_stage"]["dev"]["model"] == "Qwen/Qwen3.8-Flash-Next"
    assert card["by_stage"]["dev"]["input_tokens"] == 4000
    assert card["by_stage"]["dev"]["cache_read_input_tokens"] == 14000
    assert card["by_stage"]["dev"]["output_tokens"] == 500
    assert card["by_stage"]["dev"]["turns"] == 22


def test_security_run_has_zero_external_calls(tmp_path: Path) -> None:
    path = tmp_path / "spans.jsonl"
    write_spans(path, sample_spans())

    card = compute_scorecard(path)

    assert card["zero_external_calls"] is True
    assert card["external_scopes"] == []


def test_external_attempt_is_flagged(tmp_path: Path) -> None:
    spans = sample_spans()
    spans[1]["attributes"]["internal"] = False
    spans[1]["attributes"]["external"] = True
    path = tmp_path / "spans.jsonl"
    write_spans(path, spans)

    card = compute_scorecard(path)

    assert card["zero_external_calls"] is False
    assert "attempt:plan" in card["external_scopes"]


def test_scorecard_is_deterministic(tmp_path: Path) -> None:
    path = tmp_path / "spans.jsonl"
    write_spans(path, sample_spans())

    assert compute_scorecard(path) == compute_scorecard(path)


def test_tracing_writes_local_jsonl_and_parent_child(tmp_path: Path) -> None:
    path = tmp_path / "spans.jsonl"
    setup_tracing(path, endpoint=None)
    try:
        with span("run.command", run_id="run-1"):
            with span("attempt", stage="plan", accepted=True):
                pass
    finally:
        shutdown_tracing()

    spans = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert {item["name"] for item in spans} == {"run.command", "attempt"}
    parent = next(item for item in spans if item["name"] == "run.command")
    child = next(item for item in spans if item["name"] == "attempt")
    assert child["parent_span_id"] == parent["span_id"]
