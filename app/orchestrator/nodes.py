from __future__ import annotations

from typing import Any, Callable

from langgraph.types import interrupt

from app.config.locator import ProjectLocator, jira_project_key
from app.jira.client import JiraMCPClient


def make_ingest_node(locator: ProjectLocator) -> Callable[[dict], dict[str, Any]]:
    def ingest(state: dict[str, Any]) -> dict[str, Any]:
        issue_key = state["ticket"]["key"]
        project = locator.resolve_for_issue(issue_key)
        if project is None:
            selection = interrupt(locator.question(issue_key))
            project_id = (
                selection.get("project_id")
                if isinstance(selection, dict)
                else str(selection)
            )
            if not project_id:
                raise ValueError("project selection is required")
            project = locator.confirm(project_id, jira_project_key(issue_key))
        return {
            "project_id": next(
                project_id
                for project_id, candidate in locator.registry.projects.items()
                if candidate is project
            ),
            "jira_project_key": jira_project_key(issue_key),
            "status": "ingested",
        }

    return ingest


def build_jira_comment(state: dict[str, Any]) -> str:
    plan = (state.get("plan") or {}).get("content") or "(no plan content)"
    dev = state.get("dev") or {}
    test = state.get("test") or {}
    lines = [
        "h3. Jira Mission Control",
        "",
        f"h4. Ticket\n{state.get('ticket', {}).get('key', '-')}",
        "",
        "h4. Plan",
        str(plan),
        "",
        "h4. Dev",
        f"* accepted: {dev.get('accepted')}",
        f"* result_commit: {dev.get('result_commit') or '-'}",
        "",
        "h4. Test",
        f"* accepted: {test.get('accepted')}",
        f"* report: {test.get('report') or '-'}",
    ]
    return "\n".join(lines)


def make_jira_sync_node(
    jira: JiraMCPClient,
    *,
    transition_name: str = "已解决",
    comment_builder: Callable[[dict[str, Any]], str] = build_jira_comment,
) -> Callable[[dict], Any]:
    async def jira_sync(state: dict[str, Any]) -> dict[str, Any]:
        if not (state.get("test") or {}).get("accepted"):
            return {"status": "jira_skipped", "jira": {}}
        issue_key = state["ticket"]["key"]
        result: dict[str, Any] = {
            "comment_id": None,
            "transition": None,
            "attachments": [],
            "errors": [],
        }
        try:
            comment = await jira.add_comment(issue_key, comment_builder(state))
            result["comment_id"] = (comment or {}).get("id")
        except Exception as exc:
            result["errors"].append(f"comment: {exc}")
        try:
            result["transition"] = await jira.transition(issue_key, transition_name)
        except Exception as exc:
            result["errors"].append(f"transition: {exc}")
        screenshots = state.get("screenshots") or []
        if screenshots:
            try:
                attachment = await jira.attach_screenshots(
                    issue_key, screenshots, caption="Jira Mission Control evidence"
                )
                result["attachments"] = (attachment or {}).get("attachments", [])
            except Exception as exc:
                result["errors"].append(f"attachments: {exc}")
        return {
            "jira": result,
            "status": "jira_failed" if result["errors"] else "jira_done",
        }

    return jira_sync
