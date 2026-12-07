from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from app.config.models import ProjectConfig


class ConfigError(ValueError):
    """Raised when projects.yaml is missing, malformed, or invalid."""


class ProjectNotFound(KeyError):
    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key

    def __str__(self) -> str:
        return f"project not found: {self.key}"


class ProjectRegistry:
    def __init__(self, projects: dict[str, ProjectConfig]) -> None:
        self._projects = dict(projects)
        self._by_jira: dict[str, str] = {}
        for project_id, project in self._projects.items():
            for jira_key in project.jira_projects:
                if jira_key in self._by_jira:
                    raise ConfigError(
                        f"duplicate Jira key {jira_key!r}: "
                        f"{self._by_jira[jira_key]!r} and {project_id!r}"
                    )
                self._by_jira[jira_key] = project_id

    @property
    def projects(self) -> dict[str, ProjectConfig]:
        return dict(self._projects)

    def get(self, project_id: str) -> ProjectConfig:
        try:
            return self._projects[project_id]
        except KeyError as exc:
            raise ProjectNotFound(project_id) from exc

    def resolve_by_jira_key(self, jira_key: str) -> ProjectConfig:
        try:
            project_id = self._by_jira[jira_key]
        except KeyError as exc:
            raise ProjectNotFound(jira_key) from exc
        return self._projects[project_id]


def _require_mapping(value: Any, context: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError(f"{context} must be a mapping")
    return value


def load_registry(path: str | Path) -> ProjectRegistry:
    config_path = Path(path)
    try:
        raw_text = config_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read {config_path}: {exc}") from exc

    try:
        raw = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"YAML parse error in {config_path}: {exc}") from exc

    document = _require_mapping(raw, "projects.yaml")
    raw_projects = _require_mapping(document.get("projects"), "projects")
    if not raw_projects:
        raise ConfigError("projects must not be empty")

    projects: dict[str, ProjectConfig] = {}
    for project_id, raw_project in raw_projects.items():
        if not isinstance(project_id, str) or not project_id:
            raise ConfigError("project ids must be non-empty strings")
        try:
            projects[project_id] = ProjectConfig.model_validate(raw_project)
        except ValidationError as exc:
            raise ConfigError(f"invalid config for project {project_id}: {exc}") from exc

    return ProjectRegistry(projects)
