from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml

STAGES = ("plan", "dev", "test")
AGENT_PROFILES_FILE = "agents.yaml"
STAGE_OPTION_KEYS = (
    "max_turns",
    "max_tool_calls",
    "max_budget_usd",
    "checkpoint_after_edits",
    "effort",
)
_ENV_NAME = re.compile(r"^[A-Z_][A-Z0-9_]*$")


class RoutingError(RuntimeError):
    """Raised when a template or routing decision is invalid."""


class SecurityViolation(RoutingError):
    """Raised when a sensitive issue would use an external model."""


def resolve_model_ref(value: Any, *, source: str = "model") -> str:
    """Resolve a model name that may reference an environment variable.

    Templates may use ``${ANTHROPIC_MODEL}``/``$ANTHROPIC_MODEL`` or a bare
    environment name such as ``ANTHROPIC_MODEL``. A missing reference fails
    closed instead of being sent to the agent CLI as a literal model name.
    """
    text = str(value).strip()
    if not text:
        raise RoutingError(f"{source}: model is empty")

    expanded = os.path.expandvars(text)
    if expanded != text:
        if "$" in expanded or not expanded.strip():
            raise RoutingError(
                f"{source}: unresolved environment reference {text!r}"
            )
        return expanded

    if "$" in text:
        raise RoutingError(
            f"{source}: unresolved environment reference {text!r}"
        )

    if _ENV_NAME.fullmatch(text):
        if text not in os.environ:
            raise RoutingError(
                f"{source}: environment variable {text} is not set; "
                "set it or use a literal model name"
            )
        resolved = os.environ[text].strip()
        if not resolved:
            raise RoutingError(f"{source}: environment variable {text} is empty")
        return resolved

    return text


def _resolve_entry(entry: dict[str, Any], source: str) -> dict[str, Any]:
    resolved = dict(entry)
    resolved["model"] = resolve_model_ref(entry.get("model"), source=source)
    return resolved


def load_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise RoutingError(f"{path} must contain a YAML mapping")
    return data


def load_agent_profiles(path: str | Path | None) -> dict[str, dict[str, Any]]:
    """Load reusable agent connection profiles.

    Profiles only name environment variables; they never contain endpoint
    values or credentials.
    """
    if path is None:
        return {}
    profile_path = Path(path)
    if not profile_path.exists():
        return {}
    data = load_yaml(profile_path)
    profiles = data.get("profiles") or {}
    if not isinstance(profiles, dict):
        raise RoutingError(f"{profile_path}: profiles must be a mapping")
    for name, profile in profiles.items():
        label = f"{profile_path}:profiles.{name}"
        if not isinstance(profile, dict):
            raise RoutingError(f"{label}: expected a mapping")
        for key in ("agent", "provider", "default_model"):
            if not profile.get(key):
                raise RoutingError(f"{label}: missing {key}")
        if not isinstance(profile.get("internal"), bool):
            raise RoutingError(f"{label}: internal must be true or false")
        if profile.get("agent") == "claude-code":
            for key in ("base_url_env", "auth_token_env"):
                if not profile.get(key):
                    raise RoutingError(f"{label}: missing {key}")
    return profiles


def _expand_profile(
    entry: dict[str, Any], profiles: dict[str, dict[str, Any]], source: str
) -> dict[str, Any]:
    if not isinstance(entry, dict):
        return entry
    profile_name = entry.get("profile")
    if not profile_name:
        return dict(entry)
    profile = profiles.get(profile_name)
    if profile is None:
        raise RoutingError(f"{source}: unknown agent profile {profile_name!r}")
    expanded = {**profile, **entry}
    if not expanded.get("model"):
        expanded["model"] = profile.get("default_model")
    return expanded


def _expand_template(
    template: dict[str, Any],
    profiles: dict[str, dict[str, Any]],
    source: str,
) -> dict[str, Any]:
    if not isinstance(template, dict):
        return template
    expanded = dict(template)
    expanded["orchestrator"] = _expand_profile(
        template.get("orchestrator") or {},
        profiles,
        f"{source}.orchestrator",
    )
    expanded["stages"] = {
        stage: _expand_profile(entry, profiles, f"{source}.stages.{stage}")
        for stage, entry in (template.get("stages") or {}).items()
    }
    return expanded


def _validate_entry(entry: dict, label: str, require_agent: bool = True) -> None:
    if not isinstance(entry, dict):
        raise RoutingError(f"{label}: expected a mapping")
    keys = ("provider", "model") + (("agent",) if require_agent else ())
    for key in keys:
        if not entry.get(key):
            raise RoutingError(f"{label}: missing {key}")
    if not isinstance(entry.get("internal"), bool):
        raise RoutingError(f"{label}: 'internal' must be true or false")


def _validate_stage_limits(entry: dict, label: str) -> None:
    """Validate optional per-stage execution limits.

    ``max_turns`` and ``max_tool_calls`` use 0 for "unlimited"; omitting the
    key means the same.  Negative values and non-integers are rejected at load
    time so a misconfigured guard never starts a run silently disabled.
    """
    for key in ("max_turns", "max_tool_calls"):
        value = entry.get(key)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int):
            raise RoutingError(f"{label}: {key} must be an integer")
        if value < 0:
            raise RoutingError(
                f"{label}: {key} must be >= 0 (0 means unlimited)"
            )
    budget = entry.get("max_budget_usd")
    if budget is not None and (
        isinstance(budget, bool)
        or not isinstance(budget, (int, float))
        or budget < 0
    ):
        raise RoutingError(
            f"{label}: max_budget_usd must be >= 0 (0 means unlimited)"
        )
    checkpoint = entry.get("checkpoint_after_edits")
    if checkpoint is not None and not isinstance(checkpoint, bool):
        raise RoutingError(
            f"{label}: checkpoint_after_edits must be true or false"
        )
    effort = entry.get("effort")
    if effort is not None and (
        not isinstance(effort, str) or not effort.strip()
    ):
        raise RoutingError(f"{label}: effort must be a non-empty string")


def external_entries(template: dict[str, Any]) -> list[dict[str, Any]]:
    offenders: list[dict[str, Any]] = []
    orchestrator = template.get("orchestrator") or {}
    if orchestrator.get("internal") is not True:
        offenders.append(
            {
                "scope": "orchestrator",
                "provider": orchestrator.get("provider"),
                "model": orchestrator.get("model"),
            }
        )
    for stage in STAGES:
        entry = (template.get("stages") or {}).get(stage) or {}
        if entry.get("internal") is not True:
            offenders.append(
                {
                    "scope": stage,
                    "provider": entry.get("provider"),
                    "model": entry.get("model"),
                }
            )
    return offenders


def validate_template(template: dict[str, Any], source: str = "template") -> None:
    if not isinstance(template, dict):
        raise RoutingError(f"{source}: expected a mapping")
    name = template.get("name")
    if not name:
        raise RoutingError(f"{source}: missing name")
    _validate_entry(
        template.get("orchestrator") or {},
        f"{name}.orchestrator",
        require_agent=False,
    )
    stages = template.get("stages") or {}
    for stage in STAGES:
        if stage not in stages:
            raise RoutingError(f"{name}: missing stage {stage}")
        label = f"{name}.stages.{stage}"
        _validate_entry(stages[stage], label)
        _validate_stage_limits(stages[stage], label)
    if template.get("internal_only"):
        offenders = external_entries(template)
        if offenders:
            raise SecurityViolation(
                f"{name}: internal_only template has external entries: {offenders}"
            )


def load_templates(directory: Path) -> dict[str, dict[str, Any]]:
    directory = Path(directory)
    profiles = load_agent_profiles(directory / AGENT_PROFILES_FILE)
    templates: dict[str, dict[str, Any]] = {}
    for path in sorted(directory.glob("*.yaml")):
        if path.name in ("routing-policy.yaml", AGENT_PROFILES_FILE):
            continue
        template = _expand_template(load_yaml(path), profiles, path.name)
        validate_template(template, source=path.name)
        templates[template["name"]] = template
    if not templates:
        raise RoutingError(f"no templates found in {directory}")
    return templates


def load_policy(path: Path) -> dict[str, Any]:
    policy = load_yaml(path)
    for key in ("sensitive_labels", "sensitive_projects", "sensitive_components"):
        if not isinstance(policy.get(key, []), list):
            raise RoutingError(f"{path}: {key} must be a list")
    return policy


def _fields(issue: dict[str, Any]) -> dict[str, Any]:
    return issue.get("fields") or {}


def issue_key(issue: dict[str, Any]) -> str | None:
    return issue.get("key") or issue.get("id")


def issue_labels(issue: dict[str, Any]) -> list[str]:
    labels = issue.get("labels")
    if isinstance(labels, list):
        return [str(item) for item in labels]
    return [str(item) for item in (_fields(issue).get("labels") or [])]


def issue_project(issue: dict[str, Any]) -> str | None:
    project = issue.get("project")
    if isinstance(project, dict):
        return project.get("key")
    return (_fields(issue).get("project") or {}).get("key")


def issue_components(issue: dict[str, Any]) -> list[str]:
    components = issue.get("components")
    if isinstance(components, list):
        return [
            item if isinstance(item, str) else (item or {}).get("name")
            for item in components
            if item
        ]
    return [
        item.get("name")
        for item in (_fields(issue).get("components") or [])
        if isinstance(item, dict) and item.get("name")
    ]


def is_sensitive(
    issue: dict[str, Any], policy: dict[str, Any]
) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    labels = {label.casefold() for label in issue_labels(issue)}
    for label in policy.get("sensitive_labels") or []:
        if str(label).casefold() in labels:
            reasons.append(f"label:{label}")
    project = issue_project(issue)
    if project and project.casefold() in {
        str(item).casefold() for item in policy.get("sensitive_projects") or []
    }:
        reasons.append(f"project:{project}")
    components = {component.casefold() for component in issue_components(issue) if component}
    for component in policy.get("sensitive_components") or []:
        if str(component).casefold() in components:
            reasons.append(f"component:{component}")
    return bool(reasons), reasons


def _entry(decision: dict[str, Any], stage: str) -> dict[str, Any]:
    if stage == "orchestrator":
        return decision["orchestrator"]
    if stage not in STAGES:
        raise RoutingError(f"unknown stage: {stage}")
    return decision["stages"][stage]


def resolve(
    issue: dict[str, Any],
    templates: dict[str, dict[str, Any]],
    policy: dict[str, Any],
    override: str | None = None,
) -> dict[str, Any]:
    sensitive, reasons = is_sensitive(issue, policy)
    if sensitive:
        if override:
            if override not in templates:
                raise RoutingError(f"unknown template: {override}")
            if not templates[override].get("internal_only"):
                raise SecurityViolation(
                    f"sensitive issue cannot use non-internal template {override!r}"
                )
            name = override
        else:
            name = "security"
            if name not in templates:
                candidates = [
                    candidate
                    for candidate, template in templates.items()
                    if template.get("internal_only")
                ]
                if not candidates:
                    raise SecurityViolation("no internal_only template available")
                name = candidates[0]
    else:
        name = override or "standard"
        if name not in templates:
            raise RoutingError(f"unknown template: {name}")

    template = templates[name]
    validate_template(template)
    resolved = {
        **template,
        "orchestrator": _resolve_entry(
            template["orchestrator"], f"{name}.orchestrator"
        ),
        "stages": {
            stage: _resolve_entry(
                template["stages"][stage], f"{name}.stages.{stage}"
            )
            for stage in STAGES
        },
    }
    validate_template(resolved)
    offenders = external_entries(resolved)
    if sensitive and offenders:
        raise SecurityViolation(
            f"sensitive issue resolved to {name}, which has external entries: {offenders}"
        )

    return {
        "issue": issue_key(issue),
        "sensitive": sensitive,
        "sensitivity_reasons": reasons,
        "template": name,
        "template_sensitivity": template.get("sensitivity"),
        "template_internal_only": bool(template.get("internal_only")),
        "override": override,
        "routing_reason": "override" if override else ("jira_policy" if sensitive else "default"),
        "orchestrator": resolved["orchestrator"],
        "stages": resolved["stages"],
        "all_internal": not offenders,
        "external_entries": offenders,
    }


def validate_stage_overrides(overrides: dict[str, Any] | None) -> None:
    if overrides is None:
        return
    if not isinstance(overrides, dict):
        raise RoutingError("stage_overrides must be a mapping")
    for stage, override in overrides.items():
        if stage not in STAGES:
            raise RoutingError(f"unknown stage override: {stage}")
        if not isinstance(override, dict):
            raise RoutingError(f"stage_overrides.{stage} must be a mapping")
        agent = override.get("agent")
        if agent is not None and agent not in ("claude-code", "dsh"):
            raise RoutingError(
                f"stage_overrides.{stage}.agent must be claude-code or dsh"
            )
        model = override.get("model")
        if model is not None and (
            not isinstance(model, str) or not model.strip()
        ):
            raise RoutingError(
                f"stage_overrides.{stage}.model must be a non-empty string"
            )


def apply_stage_overrides(
    decision: dict[str, Any],
    overrides: dict[str, Any] | None,
    profiles: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Apply per-session agent/model choices while preserving security rules."""
    validate_stage_overrides(overrides)
    if not overrides:
        return decision
    stages = {
        stage: dict(entry)
        for stage, entry in (decision.get("stages") or {}).items()
    }
    for stage, override in overrides.items():
        current = stages.get(stage)
        if current is None:
            raise RoutingError(f"unknown stage override: {stage}")
        agent = override.get("agent")
        model = override.get("model")
        internal_required = bool(
            decision.get("sensitive")
            or decision.get("template_internal_only")
            or current.get("internal")
        )
        if agent is not None:
            if agent == "claude-code":
                profile_name = (
                    "claude-internal"
                    if internal_required
                    else "claude-external"
                )
            else:
                profile_name = "dsh-internal"
            profile = profiles.get(profile_name)
            if profile is None:
                raise RoutingError(
                    f"agent profile {profile_name!r} is not configured"
                )
            updated = {**profile, "profile": profile_name}
            for key in STAGE_OPTION_KEYS:
                if key in current:
                    updated[key] = current[key]
            selected_model = model or profile.get("default_model")
            if selected_model is None:
                raise RoutingError(
                    f"stage_overrides.{stage}: model is required for {agent}"
                )
            updated["model"] = resolve_model_ref(
                selected_model, source=f"stage_overrides.{stage}.model"
            )
            updated.pop("default_model", None)
            stages[stage] = updated
        elif model is not None:
            updated = dict(current)
            updated["model"] = resolve_model_ref(
                model, source=f"stage_overrides.{stage}.model"
            )
            stages[stage] = updated

    result = {
        **decision,
        "stages": stages,
        "stage_overrides": overrides,
    }
    offenders = external_entries(result)
    result["external_entries"] = offenders
    result["all_internal"] = not offenders
    if decision.get("sensitive") and offenders:
        raise SecurityViolation(
            "sensitive issue cannot use external stage overrides: "
            f"{offenders}"
        )
    return result
