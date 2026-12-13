import json
from pathlib import Path

import pytest

from app.adapters.claude import ClaudeAdapter, parse_stream
from app.routing.resolver import SecurityViolation, load_policy, load_templates, resolve

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = ROOT / "templates"
FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "claude_stream.jsonl"

SECURE_ISSUE = {
    "key": "SEC-101",
    "fields": {"project": {"key": "SEC"}, "labels": ["security"], "components": []},
}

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
def standard_decision() -> dict:
    templates = load_templates(TEMPLATES)
    policy = load_policy(TEMPLATES / "routing-policy.yaml")
    return resolve(STANDARD_ISSUE, templates, policy)


@pytest.fixture()
def secure_decision() -> dict:
    templates = load_templates(TEMPLATES)
    policy = load_policy(TEMPLATES / "routing-policy.yaml")
    return resolve(SECURE_ISSUE, templates, policy)


def test_render_writes_settings_and_mcp_files(tmp_path: Path) -> None:
    adapter = ClaudeAdapter(
        settings={"permissions": {"allow": ["Read"]}},
        mcp_servers={"jira": {"command": "python", "args": ["server.py"]}},
    )

    rendered = adapter.render(tmp_path)

    settings = json.loads(rendered.settings_path.read_text(encoding="utf-8"))
    mcp = json.loads(rendered.mcp_path.read_text(encoding="utf-8"))
    assert settings["permissions"]["allow"] == ["Read"]
    assert mcp == {"mcpServers": {"jira": {"command": "python", "args": ["server.py"]}}}


def test_build_invocation_includes_config_and_limits(
    standard_decision: dict, tmp_path: Path
) -> None:
    adapter = ClaudeAdapter(settings={"permissions": {"allow": ["Read"]}})

    invocation = adapter.build_invocation(
        standard_decision,
        "plan",
        tmp_path,
        prompt="plan it",
        allowed_tools=["Read", "Grep"],
        max_budget_usd=0.5,
        permission_mode="acceptEdits",
    )

    command = invocation.command
    assert command[:3] == ["claude", "-p", "plan it"]
    assert "--settings" in command
    assert "--mcp-config" in command
    assert "--strict-mcp-config" in command
    assert "--model" in command
    assert "stream-json" in command
    assert "--allowedTools" in command
    assert "--max-budget-usd" in command
    assert "--permission-mode" in command
    assert invocation.env == {
        "ANTHROPIC_BASE_URL": "https://external.example/v1",
        "ANTHROPIC_AUTH_TOKEN": "external-test-token",
    }


def test_build_invocation_resumes_session(
    standard_decision: dict, tmp_path: Path
) -> None:
    invocation = ClaudeAdapter().build_invocation(
        standard_decision,
        "plan",
        tmp_path,
        resume_session_id="session-9",
        extra_dirs=[tmp_path / "old-artifacts"],
    )

    assert "--resume" in invocation.command
    assert invocation.command[invocation.command.index("--resume") + 1] == "session-9"
    assert str((tmp_path / "old-artifacts").resolve()) in invocation.command


def test_zero_budget_omits_budget_flag(
    standard_decision: dict, tmp_path: Path
) -> None:
    invocation = ClaudeAdapter().build_invocation(
        standard_decision, "plan", tmp_path, max_budget_usd=0
    )

    assert "--max-budget-usd" not in invocation.command


def test_build_invocation_rejects_agent_mismatch(tmp_path: Path) -> None:
    adapter = ClaudeAdapter()
    decision = {
        "stages": {
            "dev": {
                "agent": "dsh",
                "provider": "automodel",
                "model": "dsh-model",
                "internal": True,
            }
        },
        "orchestrator": {},
    }

    with pytest.raises(Exception, match="dsh"):
        adapter.build_invocation(decision, "dev", tmp_path)


def test_parse_stream_normalizes_events() -> None:
    events = parse_stream(FIXTURE.read_text(encoding="utf-8").splitlines(), stage="plan")

    assert [event["type"] for event in events] == [
        "session_started",
        "text",
        "tool_use",
        "tool_result",
        "result",
    ]
    assert events[0]["session_id"] == "sess-1"
    assert events[1]["text"] == "I will inspect the repo."
    assert events[2]["name"] == "Read"
    assert events[3]["tool_use_id"] == "t1"
    assert events[4]["is_error"] is False
    assert events[4]["total_cost_usd"] == 0.01
    assert all(event["stage"] == "plan" for event in events)


def test_parse_stream_skips_non_json_lines() -> None:
    events = parse_stream(["not json", '{"type":"result","subtype":"success"}'])

    assert len(events) == 1
    assert events[0]["type"] == "result"


def test_security_decision_stays_internal(secure_decision: dict) -> None:
    assert secure_decision["all_internal"] is True

    with pytest.raises(SecurityViolation):
        resolve(
            SECURE_ISSUE,
            load_templates(TEMPLATES),
            load_policy(TEMPLATES / "routing-policy.yaml"),
            override="standard",
        )
