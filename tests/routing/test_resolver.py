import copy
from pathlib import Path

import pytest

from app.routing.commands import build_claude_command, build_dsh_command
from app.routing.resolver import (
    RoutingError,
    SecurityViolation,
    apply_stage_overrides,
    external_entries,
    is_sensitive,
    load_agent_profiles,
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


@pytest.fixture(autouse=True)
def _connection_env(monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_MODEL", "test-model")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://external.example/v1")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "external-test-token")
    monkeypatch.setenv("INTERNAL_ANTHROPIC_MODEL", "internal-test-model")
    monkeypatch.setenv("INTERNAL_ANTHROPIC_BASE_URL", "https://internal.example/v1")
    monkeypatch.setenv("INTERNAL_ANTHROPIC_AUTH_TOKEN", "internal-test-token")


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
    templates: dict, policy: dict
) -> None:
    decision = resolve(STANDARD_ISSUE, templates, policy)

    assert decision["sensitive"] is False
    assert decision["template"] == "standard"
    assert decision["stages"]["plan"]["model"] == "test-model"
    assert decision["stages"]["test"]["model"] == "test-model"
    assert decision["stages"]["dev"]["model"] == "test-model"
    assert decision["orchestrator"]["model"] == "test-model"
    assert decision["stages"]["plan"]["base_url_env"] == "ANTHROPIC_BASE_URL"
    assert decision["all_internal"] is False
    scopes = {entry["scope"] for entry in decision["external_entries"]}
    assert {"orchestrator", "plan", "dev", "test"} <= scopes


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


def test_security_stages_use_claude_internal(
    templates: dict, policy: dict
) -> None:
    decision = resolve(SECURE_ISSUE, templates, policy)

    command = build_claude_command(decision, "plan")

    assert command["model"] == "internal-test-model"
    assert command["internal"] is True
    assert command["env"]["ANTHROPIC_BASE_URL"] == "https://internal.example/v1"
    assert command["env"]["ANTHROPIC_AUTH_TOKEN"] == "internal-test-token"


def test_dsh_command_patch_and_env(templates: dict, policy: dict) -> None:
    decision = resolve(STANDARD_ISSUE, templates, policy)
    decision = apply_stage_overrides(
        decision,
        {"dev": {"agent": "dsh"}},
        load_agent_profiles(TEMPLATES / "agents.yaml"),
    )

    command = build_dsh_command(decision, "dev")

    assert command["model"] == "Qwen/Qwen3.8-Flash-Next"
    assert "--patch" in command["args"]
    assert "AUTOMODEL_API_KEY" in command["env_from_dsh"]
    assert command["internal"] is True


def test_standard_claude_command_uses_external_profile(
    templates: dict, policy: dict
) -> None:
    decision = resolve(STANDARD_ISSUE, templates, policy)

    command = build_claude_command(decision, "plan")

    assert command["model"] == "test-model"
    assert command["internal"] is False
    assert command["env"] == {
        "ANTHROPIC_BASE_URL": "https://external.example/v1",
        "ANTHROPIC_AUTH_TOKEN": "external-test-token",
    }


def test_stage_model_override_keeps_external_profile(
    templates: dict, policy: dict
) -> None:
    decision = resolve(STANDARD_ISSUE, templates, policy)

    decision = apply_stage_overrides(
        decision,
        {"plan": {"model": "override-model"}},
        load_agent_profiles(TEMPLATES / "agents.yaml"),
    )

    assert decision["stages"]["plan"]["model"] == "override-model"
    assert decision["stages"]["plan"]["base_url_env"] == "ANTHROPIC_BASE_URL"
    assert decision["all_internal"] is False


def test_sensitive_stage_override_forces_internal_profile(
    templates: dict, policy: dict
) -> None:
    decision = resolve(SECURE_ISSUE, templates, policy)

    decision = apply_stage_overrides(
        decision,
        {"plan": {"agent": "claude-code", "model": "internal-override"}},
        load_agent_profiles(TEMPLATES / "agents.yaml"),
    )

    assert decision["stages"]["plan"]["provider"] == "internal-anthropic"
    assert decision["stages"]["plan"]["base_url_env"] == "INTERNAL_ANTHROPIC_BASE_URL"
    assert decision["stages"]["plan"]["internal"] is True
    assert decision["all_internal"] is True


def test_standard_dev_stage_declares_execution_limits(
    templates: dict, policy: dict, monkeypatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_MODEL", "test-model")

    dev = resolve(STANDARD_ISSUE, templates, policy)["stages"]["dev"]

    assert dev.get("max_turns") is None
    assert dev["max_tool_calls"] == 0
    assert dev["max_budget_usd"] == 0
    assert dev["checkpoint_after_edits"] is True


def test_zero_limits_mean_unlimited(templates: dict) -> None:
    template = copy.deepcopy(templates["standard"])
    template["stages"]["plan"]["max_turns"] = 0
    template["stages"]["plan"]["max_tool_calls"] = 0
    template["stages"]["plan"]["max_budget_usd"] = 0

    validate_template(template)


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


def test_security_missing_internal_model_fails_closed(
    templates: dict, policy: dict, monkeypatch
) -> None:
    monkeypatch.delenv("INTERNAL_ANTHROPIC_MODEL", raising=False)

    with pytest.raises(RoutingError, match="INTERNAL_ANTHROPIC_MODEL"):
        resolve(SECURE_ISSUE, templates, policy)


def test_stage_override_rejects_unknown_agent(
    templates: dict, policy: dict
) -> None:
    with pytest.raises(RoutingError, match="agent"):
        apply_stage_overrides(
            resolve(STANDARD_ISSUE, templates, policy),
            {"plan": {"agent": "unknown"}},
            load_agent_profiles(TEMPLATES / "agents.yaml"),
        )


def test_missing_connection_env_fails_closed(
    templates: dict, policy: dict, monkeypatch
) -> None:
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)

    with pytest.raises(RoutingError, match="ANTHROPIC_BASE_URL"):
        build_claude_command(
            resolve(STANDARD_ISSUE, templates, policy),
            "plan",
        )


def test_missing_auth_token_fails_closed(
    templates: dict, policy: dict, monkeypatch
) -> None:
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)

    with pytest.raises(RoutingError, match="ANTHROPIC_AUTH_TOKEN"):
        build_claude_command(
            resolve(STANDARD_ISSUE, templates, policy),
            "plan",
        )


def test_security_missing_internal_base_fails_closed(
    templates: dict, policy: dict, monkeypatch
) -> None:
    monkeypatch.delenv("INTERNAL_ANTHROPIC_BASE_URL", raising=False)

    with pytest.raises(RoutingError, match="INTERNAL_ANTHROPIC_BASE_URL"):
        build_claude_command(
            resolve(SECURE_ISSUE, templates, policy),
            "plan",
        )


def test_security_missing_internal_token_fails_closed(
    templates: dict, policy: dict, monkeypatch
) -> None:
    monkeypatch.delenv("INTERNAL_ANTHROPIC_AUTH_TOKEN", raising=False)

    with pytest.raises(RoutingError, match="INTERNAL_ANTHROPIC_AUTH_TOKEN"):
        build_claude_command(
            resolve(SECURE_ISSUE, templates, policy),
            "plan",
        )
