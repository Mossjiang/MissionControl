import json
from pathlib import Path

import pytest
import yaml

from app.adapters.dsh import DshAdapter, parse_ndjson
from app.routing.resolver import load_policy, load_templates, resolve

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = ROOT / "templates"
FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "dsh_events.jsonl"

STANDARD_ISSUE = {
    "key": "DEMO-201",
    "fields": {"project": {"key": "DEMO"}, "labels": [], "components": []},
}


@pytest.fixture(autouse=True)
def _connection_env(monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_MODEL", "test-model")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://external.example/v1")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "external-test-token")
    monkeypatch.setenv("INTERNAL_ANTHROPIC_MODEL", "internal-test-model")
    monkeypatch.setenv("INTERNAL_ANTHROPIC_BASE_URL", "https://internal.example/v1")
    monkeypatch.setenv("INTERNAL_ANTHROPIC_AUTH_TOKEN", "internal-test-token")


@pytest.fixture()
def decision() -> dict:
    entry = {
        "agent": "dsh",
        "provider": "automodel",
        "model": "Qwen/Qwen3.8-Flash-Next",
        "internal": True,
    }
    return {
        "stages": {"plan": entry, "dev": dict(entry), "test": dict(entry)},
        "orchestrator": dict(entry),
    }


@pytest.fixture()
def standard_decision() -> dict:
    return resolve(
        STANDARD_ISSUE,
        load_templates(TEMPLATES),
        load_policy(TEMPLATES / "routing-policy.yaml"),
    )


def test_render_patch_matches_spike_shape(decision: dict, tmp_path: Path) -> None:
    adapter = DshAdapter()

    patch_path = adapter.render_patch(tmp_path, decision, "dev")
    patch = yaml.safe_load(patch_path.read_text(encoding="utf-8"))

    by_id = {entry["id"]: entry for entry in patch}
    assert by_id["agent-default-model"]["config"]["provider"] == "automodel"
    assert by_id["agent-default-model"]["config"]["model"] == "Qwen/Qwen3.8-Flash-Next"
    provider = by_id["llm-pi-ai"]["config"]["providers"]["automodel"]
    assert provider["apiKeyEnv"] == "AUTOMODEL_API_KEY"
    assert provider["api"] == "openai-completions"
    assert "apiKey" not in provider
    assert "secret" not in patch_path.read_text(encoding="utf-8").lower()


def test_build_invocation_replaces_patch_and_adds_session(
    decision: dict, tmp_path: Path
) -> None:
    adapter = DshAdapter()

    invocation = adapter.build_invocation(
        decision, "dev", tmp_path, prompt="implement it", session_id="sess-9"
    )

    assert invocation.command[0] == "dsh"
    assert "--profile" in invocation.command
    assert "headless" in invocation.command
    assert "--patch" in invocation.command
    patch_index = invocation.command.index("--patch")
    assert invocation.command[patch_index + 1].endswith("dsh-patch.yml")
    assert "--session-id" in invocation.command
    assert invocation.command[-1] == "-"
    assert invocation.stdin == "implement it"
    assert invocation.env_from_dsh == ["AUTOMODEL_API_KEY"]
    assert str(invocation.patch_path) in invocation.command


def test_render_rejects_non_dsh_stage(
    standard_decision: dict, tmp_path: Path
) -> None:
    adapter = DshAdapter()

    with pytest.raises(Exception, match="claude-code"):
        adapter.render_patch(tmp_path, standard_decision, "plan")


def test_parse_ndjson_normalizes_events() -> None:
    events = parse_ndjson(FIXTURE.read_text(encoding="utf-8").splitlines(), stage="dev")

    assert [event["type"] for event in events] == [
        "session_started",
        "status",
        "thinking",
        "text",
        "result",
    ]
    assert events[0]["session_id"] == "dsh-1"
    assert events[1]["status"] == "running"
    assert events[2]["text"] == "checking the repository"
    assert events[3]["text"] == "done"
    assert events[4]["text"] == "OK"
    assert events[4]["usage"] == {"input_tokens": 10, "output_tokens": 2}
    assert all(event["stage"] == "dev" for event in events)


def test_parse_ndjson_skips_non_json_lines() -> None:
    events = parse_ndjson(["not json", '{"type":"text","text":"ok"}'])

    assert events == [{"type": "text", "text": "ok", "stage": None}]


def test_unknown_provider_is_rejected(decision: dict, tmp_path: Path) -> None:
    adapter = DshAdapter(provider_configs={})
    decision = json.loads(json.dumps(decision))
    decision["stages"]["dev"]["provider"] = "unknown-provider"

    with pytest.raises(Exception, match="unknown-provider"):
        adapter.render_patch(tmp_path, decision, "dev")
