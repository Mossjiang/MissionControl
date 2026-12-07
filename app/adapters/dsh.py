from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

import yaml

from app.routing.commands import build_dsh_command
from app.routing.resolver import RoutingError

DEFAULT_PROVIDER_CONFIGS: dict[str, dict[str, Any]] = {
    "automodel": {
        "displayName": "automodel",
        "apiKeyEnv": "AUTOMODEL_API_KEY",
        "api": "openai-completions",
        "baseURL": "https://gateway.example.com/v1",
        "modelName": "autoQwen",
    }
}


@dataclass(frozen=True)
class DshInvocation:
    command: list[str]
    env_from_dsh: list[str]
    patch_path: Path
    stdin: str


class DshAdapter:
    def __init__(self, provider_configs: dict[str, dict[str, Any]] | None = None) -> None:
        self.provider_configs = (
            DEFAULT_PROVIDER_CONFIGS if provider_configs is None else provider_configs
        )

    def render_patch(
        self, run_dir: Path, decision: dict[str, Any], stage: str
    ) -> Path:
        if stage not in ("plan", "dev", "test"):
            raise RoutingError(f"unknown stage: {stage}")
        entry = decision["stages"][stage]
        if entry.get("agent") != "dsh":
            raise RoutingError(
                f"{stage} is assigned to {entry.get('agent')}, not dsh"
            )
        provider = entry.get("provider")
        if provider not in self.provider_configs:
            raise RoutingError(f"unknown-provider: {provider}")
        provider_config = dict(self.provider_configs[provider])
        model = entry["model"]
        base_url = (
            os.environ.get("AUTOMODEL_BASE_URL")
            if provider == "automodel"
            else provider_config.get("baseURL")
        )
        if base_url:
            provider_config["baseURL"] = base_url
        model_name = provider_config.pop("modelName", "dsh-model")
        provider_config["models"] = [{"id": model, "name": model_name}]
        patch = [
            {
                "id": "agent-default-model",
                "name": "@deepseek-ai/dsh-agent-default-model",
                "config": {"provider": provider, "model": model},
            },
            {
                "id": "llm-pi-ai",
                "name": "@deepseek-ai/dsh-llm-pi-ai",
                "config": {"providers": {provider: provider_config}},
            },
        ]
        Path(run_dir).mkdir(parents=True, exist_ok=True)
        patch_path = Path(run_dir) / "dsh-patch.yml"
        patch_path.write_text(
            yaml.safe_dump(patch, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        return patch_path

    def build_invocation(
        self,
        decision: dict[str, Any],
        stage: str,
        run_dir: Path,
        *,
        prompt: str = "",
        session_id: str | None = None,
    ) -> DshInvocation:
        base = build_dsh_command(decision, stage)
        patch_path = self.render_patch(run_dir, decision, stage)
        args = list(base["args"])
        patch_index = args.index("--patch")
        args[patch_index + 1] = str(patch_path)
        if session_id:
            args[-1:-1] = ["--session-id", session_id]
        return DshInvocation(
            command=["dsh", *args],
            env_from_dsh=list(base["env_from_dsh"]),
            patch_path=patch_path,
            stdin=prompt,
        )


def _text_of(raw: dict[str, Any]) -> str:
    for key in ("text", "thinking", "final_text", "content", "delta"):
        value = raw.get(key)
        if isinstance(value, str):
            return value
    return ""


def parse_ndjson(
    lines: Iterable[str], stage: str | None = None
) -> list[dict[str, Any]]:
    """Normalize dsh NDJSON events into mission-control events."""
    events: list[dict[str, Any]] = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            raw = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if not isinstance(raw, dict):
            continue
        event_type = raw.get("type")
        if event_type == "session":
            events.append(
                {
                    "type": "session_started",
                    "session_id": raw.get("session_id") or raw.get("id"),
                    "model": raw.get("model"),
                    "stage": stage,
                }
            )
        elif event_type == "status":
            events.append(
                {
                    "type": "status",
                    "status": raw.get("status"),
                    "message": raw.get("message"),
                    "stage": stage,
                }
            )
        elif event_type == "thinking":
            events.append(
                {"type": "thinking", "text": _text_of(raw), "stage": stage}
            )
        elif event_type == "text":
            events.append({"type": "text", "text": _text_of(raw), "stage": stage})
        elif event_type == "final":
            events.append(
                {
                    "type": "result",
                    "text": _text_of(raw),
                    "usage": raw.get("usage"),
                    "stage": stage,
                }
            )
        elif event_type:
            events.append({"type": str(event_type), "stage": stage})
    return events
