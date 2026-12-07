from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

STAGES = ("plan", "dev", "test")


class RoutingError(RuntimeError):
    """Raised when a template or routing decision is invalid."""


class SecurityViolation(RoutingError):
    """Raised when a sensitive issue would use an external model."""


def load_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise RoutingError(f"{path} must contain a YAML mapping")
    return data


def _validate_entry(entry: dict, label: str, require_agent: bool = True) -> None:
    if not isinstance(entry, dict):
        raise RoutingError(f"{label}: expected a mapping")
    keys = ("provider", "model") + (("agent",) if require_agent else ())
    for key in keys:
        if not entry.get(key):
            raise RoutingError(f"{label}: missing {key}")
    if not isinstance(entry.get("internal"), bool):
        raise RoutingError(f"{label}: 'internal' must be true or false")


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
        _validate_entry(stages[stage], f"{name}.stages.{stage}")
    if template.get("internal_only"):
        offenders = external_entries(template)
        if offenders:
            raise SecurityViolation(
                f"{name}: internal_only template has external entries: {offenders}"
            )


def load_templates(directory: Path) -> dict[str, dict[str, Any]]:
    templates: dict[str, dict[str, Any]] = {}
    for path in sorted(Path(directory).glob("*.yaml")):
        if path.name == "routing-policy.yaml":
            continue
        template = load_yaml(path)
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
    offenders = external_entries(template)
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
        "override": override,
        "routing_reason": "override" if override else ("jira_policy" if sensitive else "default"),
        "orchestrator": template["orchestrator"],
        "stages": template["stages"],
        "all_internal": not offenders,
        "external_entries": offenders,
    }
