from __future__ import annotations

import os
from typing import Any

from app.routing.resolver import RoutingError, STAGES, resolve_model_ref


def _required_env(name: str, source: str) -> str:
    value = os.environ.get(name)
    if value is None or not value.strip():
        raise RoutingError(
            f"{source}: environment variable {name} is not set or empty"
        )
    return value


def _entry(decision: dict[str, Any], stage: str) -> dict[str, Any]:
    if stage == "orchestrator":
        return decision["orchestrator"]
    if stage not in STAGES:
        raise RoutingError(f"unknown stage: {stage}")
    return decision["stages"][stage]


def build_claude_command(
    decision: dict[str, Any], stage: str, prompt: str = "<task>"
) -> dict[str, Any]:
    entry = _entry(decision, stage)
    if entry.get("agent") != "claude-code":
        raise RoutingError(
            f"{stage} is assigned to {entry.get('agent')}, not claude-code"
        )
    model = resolve_model_ref(entry["model"], source=f"{stage}.model")
    env: dict[str, str] = {}
    base_url_env = entry.get("base_url_env")
    auth_token_env = entry.get("auth_token_env")
    if entry.get("provider") == "internal-anthropic":
        base_url_env = base_url_env or "INTERNAL_ANTHROPIC_BASE_URL"
        auth_token_env = auth_token_env or "INTERNAL_ANTHROPIC_AUTH_TOKEN"
    if base_url_env:
        env["ANTHROPIC_BASE_URL"] = _required_env(
            str(base_url_env), f"{stage}.base_url_env"
        )
    if auth_token_env:
        env["ANTHROPIC_AUTH_TOKEN"] = _required_env(
            str(auth_token_env), f"{stage}.auth_token_env"
        )
    return {
        "agent": "claude-code",
        "stage": stage,
        "model": model,
        "internal": entry["internal"],
        "command": [
            "claude",
            "-p",
            prompt,
            "--model",
            model,
            "--output-format",
            "stream-json",
            "--verbose",
        ],
        "env": env,
    }


def build_dsh_command(decision: dict[str, Any], stage: str) -> dict[str, Any]:
    entry = _entry(decision, stage)
    if entry.get("agent") != "dsh":
        raise RoutingError(f"{stage} is assigned to {entry.get('agent')}, not dsh")
    patch = os.environ.get(
        "DSH_AUTOMODEL_PATCH",
        r"C:\agent-worktrees\dsh-patches\headless-automodel.yml",
    )
    return {
        "agent": "dsh",
        "stage": stage,
        "model": resolve_model_ref(entry["model"], source=f"{stage}.model"),
        "internal": entry["internal"],
        "args": [
            "--profile",
            "headless",
            "--patch",
            patch,
            "--json",
            "--permission-mode",
            "workspace-write",
            "--approval-policy",
            "never",
            "-",
        ],
        "env_from_dsh": ["AUTOMODEL_API_KEY"] if entry.get("provider") == "automodel" else [],
    }
