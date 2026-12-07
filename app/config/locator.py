from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from app.config.loader import ProjectNotFound, ProjectRegistry, load_registry
from app.config.models import ProjectConfig


class LocatorError(ValueError):
    """Raised when a missing project mapping cannot be confirmed."""


def jira_project_key(issue_key: str) -> str:
    if "-" not in issue_key:
        return issue_key.upper()
    return issue_key.split("-", 1)[0].upper()


class ProjectLocator:
    def __init__(
        self,
        registry: ProjectRegistry,
        projects_path: str | Path | None = None,
    ) -> None:
        self.registry = registry
        self.projects_path = Path(projects_path) if projects_path else None

    def resolve_for_issue(self, issue_key: str) -> ProjectConfig | None:
        try:
            return self.registry.resolve_by_jira_key(jira_project_key(issue_key))
        except ProjectNotFound:
            return None

    def question(self, issue_key: str) -> dict[str, Any]:
        key = jira_project_key(issue_key)
        return {
            "type": "project_unresolved",
            "jira_key": key,
            "issue_key": issue_key,
            "question": (
                f"No local project is mapped to Jira project {key!r}. "
                "Which project should handle this ticket?"
            ),
            "candidates": [
                {
                    "project_id": project_id,
                    "repo_path": project.repo_path,
                    "components": sorted(project.components),
                }
                for project_id, project in self.registry.projects.items()
            ],
        }

    def confirm(self, project_id: str, jira_key: str) -> ProjectConfig:
        if self.projects_path is None:
            raise LocatorError("projects path is required to persist a mapping")
        try:
            existing = self.registry.resolve_by_jira_key(jira_key)
        except ProjectNotFound:
            existing = None
        if existing is not None:
            if existing == self.registry.get(project_id):
                return existing
            raise LocatorError(f"Jira key {jira_key!r} is already mapped")
        try:
            project = self.registry.get(project_id)
        except ProjectNotFound as exc:
            raise LocatorError(f"unknown project: {project_id}") from exc

        raw = yaml.safe_load(self.projects_path.read_text(encoding="utf-8")) or {}
        projects = raw.get("projects") if isinstance(raw, dict) else None
        if not isinstance(projects, dict) or project_id not in projects:
            raise LocatorError(f"project {project_id!r} is not in projects.yaml")
        raw_project = projects[project_id]
        keys = raw_project.setdefault("jira_projects", [])
        if jira_key in keys:
            return project
        for other_id, other in projects.items():
            if other_id != project_id and jira_key in (other.get("jira_projects") or []):
                raise LocatorError(f"Jira key {jira_key!r} is already mapped")
        keys.append(jira_key)
        temporary = self.projects_path.with_suffix(self.projects_path.suffix + ".tmp")
        temporary.write_text(
            yaml.safe_dump(raw, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        temporary.replace(self.projects_path)
        self.registry = load_registry(self.projects_path)
        return self.registry.get(project_id)
