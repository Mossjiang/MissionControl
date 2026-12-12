from pathlib import Path

import pytest

from app.routing.commands import build_claude_command, build_dsh_command
from app.routing.resolver import (
    RoutingError,
    SecurityViolation,
    external_entries,
    is_sensitive,
    load_policy,
    load_templates,
    resolve,
    validate_template,
)

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = ROOT / "templates"

SECURE_ISSUE = {
    "key": "SEC-101",
    "fields": {
        "project": {"key": "SEC"},
        "labels": ["security"],
        "components": [{"name": "auth"}],
    },
}

STANDARD_ISSUE = {
    "key": "DEMO-201",
    "fields": {
        "project": {"key": "DEMO"},
        "labels": [],
        "components": [{"name": "reporting"}],
    },
}


@pytest.fixture(scope="module")
def templates() -> dict:
    return load_templates(TEMPLATES)


@pytest.fixture(scope="module")
def policy() -> dict:
    return load_policy(TEMPLATES / "routing-policy.yaml")


def test_secure_label_forces_security_template(templates: dict, policy: dict) -> None:
    decision = resolve(SECURE_ISSUE, templates, policy)

    assert decision["sensitive"] is True
    assert decision["template"] == "security"
    assert decision["all_internal"] is True
    assert decision["external_entries"] == []
    assert "label:security" in decision["sensitivity_reasons"]


def test_standard_issue_resolves_models_from_env(
    templates: dict, policy: dict, monkeypatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_MODEL", "test-model")

    decision = resolve(STANDARD_ISSUE, templates, policy)

    assert decision["sensitive"] is False
    assert decision["template"] == "standard"
    assert decision["stages"]["plan"]["model"] == "test-model"
    assert decision["stages"]["test"]["model"] == "test-model"
    assert decision["stages"]["dev"]["model"] == "test-model"
    assert decision["orchestrator"]["model"] == "test-model"
    assert decision["all_internal"] is False
    scopes = {entry["scope"] for entry in decision["external_entries"]}
    assert {"orchestrator", "plan", "test"} <= scopes
    assert "dev" not in scopes


def test_standard_issue_fails_closed_without_model_env(
    templates: dict, policy: dict, monkeypatch
) -> None:
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)

    with pytest.raises(RoutingError, match="ANTHROPIC_MODEL"):
        resolve(STANDARD_ISSUE, templates, policy)


def test_sensitive_override_to_external_template_rejected(
    templates: dict, policy: dict
) -> None:
    with pytest.raises(SecurityViolation):
        resolve(SECURE_ISSUE, templates, policy, override="standard")


def test_standard_can_override_to_security(templates: dict, policy: dict) -> None:
    decision = resolve(STANDARD_ISSUE, templates, policy, override="security")

    assert decision["template"] == "security"
    assert decision["all_internal"] is True
    assert decision["routing_reason"] == "override"


def test_sensitive_project_and_component(policy: dict) -> None:
    issue = {
        "key": "SEC-9",
        "fields": {
            "project": {"key": "SEC"},
            "labels": [],
            "components": [{"name": "payment"}],
        },
    }

    sensitive, reasons = is_sensitive(issue, policy)

    assert sensitive is True
    assert "project:SEC" in reasons
    assert "component:payment" in reasons


def test_chinese_security_label_is_sensitive(templates: dict, policy: dict) -> None:
    issue = {
        "key": "DEMO-101",
        "fields": {"project": {"key": "DEMO"}, "labels": ["安全"]},
    }

    decision = resolve(issue, templates, policy)

    assert decision["sensitive"] is True
    assert decision["template"] == "security"
    assert "label:安全" in decision["sensitivity_reasons"]


def test_normalized_issue_shape(templates: dict, policy: dict) -> None:
    issue = {
        "key": "SEC-10",
        "project": {"key": "SEC"},
        "labels": ["internal-only"],
        "components": ["auth"],
    }

    decision = resolve(issue, templates, policy)

    assert decision["sensitive"] is True
    assert decision["template"] == "security"


def test_internal_only_template_with_external_entry_rejected() -> None:
    bad = {
        "name": "bad",
        "internal_only": True,
        "orchestrator": {
            "provider": "internal-anthropic",
            "model": "internal-claude",
            "internal": True,
        },
        "stages": {
            "plan": {
                "agent": "claude-code",
                "provider": "internal-anthropic",
                "model": "internal-claude",
                "internal": True,
            },
            "dev": {
                "agent": "dsh",
                "provider": "automodel",
                "model": "Qwen/Qwen3.8-Flash-Next",
                "internal": True,
            },
            "test": {
                "agent": "claude-code",
                "provider": "anthropic",
                "model": "claude-haiku",
                "internal": False,
            },
        },
    }

    with pytest.raises(SecurityViolation):
        validate_template(bad)


def test_external_entries_lists_offending_scopes() -> None:
    template = {
        "name": "external",
        "orchestrator": {"provider": "deepseek", "model": "deepseek-chat", "internal": False},
        "stages": {
            "plan": {"agent": "claude-code", "provider": "anthropic", "model": "sonnet", "internal": False},
            "dev": {"agent": "dsh", "provider": "automodel", "model": "qwen", "internal": True},
            "test": {"agent": "claude-code", "provider": "anthropic", "model": "haiku", "internal": False},
        },
    }

    assert {entry["scope"] for entry in external_entries(template)} == {
        "orchestrator",
        "plan",
        "test",
    }


def test_security_stages_use_dsh(templates: dict, policy: dict) -> None:
    decision = resolve(SECURE_ISSUE, templates, policy)

    command = build_dsh_command(decision, "plan")

    assert command["model"] == "Qwen/Qwen3.8-Flash-Next"
    assert "--patch" in command["args"]
    assert command["internal"] is True


def test_dsh_command_patch_and_env(templates: dict, policy: dict) -> None:
    decision = resolve(SECURE_ISSUE, templates, policy)

    command = build_dsh_command(decision, "dev")

    assert command["model"] == "Qwen/Qwen3.8-Flash-Next"
    assert "--patch" in command["args"]
    assert "AUTOMODEL_API_KEY" in command["env_from_dsh"]
    assert command["internal"] is True


def test_standard_claude_command_has_no_internal_env(
    templates: dict, policy: dict, monkeypatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_MODEL", "test-model")

    decision = resolve(STANDARD_ISSUE, templates, policy)

    command = build_claude_command(decision, "plan")

    assert command["model"] == "test-model"
    assert command["internal"] is False
    assert command["env"] == {}


def test_standard_dev_stage_declares_execution_limits(
    templates: dict, policy: dict, monkeypatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_MODEL", "test-model")

    dev = resolve(STANDARD_ISSUE, templates, policy)["stages"]["dev"]

    assert dev["max_tool_calls"] == 40
    assert dev["max_turns"] == 60
    assert dev["max_budget_usd"] == 8
    assert dev["checkpoint_after_edits"] is True


def test_invalid_stage_limit_is_rejected() -> None:
    template = {
        "name": "bad",
        "orchestrator": {
            "provider": "internal-anthropic",
            "model": "internal-claude",
            "internal": True,
        },
        "stages": {
            stage: {
                "agent": "claude-code",
                "provider": "internal-anthropic",
                "model": "internal-claude",
                "internal": True,
            }
            for stage in ("plan", "test")
        },
    }
    template["stages"]["dev"] = {
        "agent": "claude-code",
        "provider": "internal-anthropic",
        "model": "internal-claude",
        "internal": True,
        "max_tool_calls": "many",
    }

    with pytest.raises(RoutingError, match="max_tool_calls"):
        validate_template(template)
