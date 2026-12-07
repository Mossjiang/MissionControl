from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Protocol


class JiraError(RuntimeError):
    """Base error for Jira MCP calls."""


class JiraToolError(JiraError):
    """Raised when the underlying MCP tool fails."""


class JiraWriteDisabled(JiraError):
    """Raised when a write is attempted with writes disabled."""


class JiraPermissionError(JiraError):
    """Raised when a transition is outside the allowlist."""


class JiraToolkit(Protocol):
    async def call(self, name: str, arguments: dict[str, Any]) -> Any: ...


class MCPToolkit:
    def __init__(self, tools: list[Any]) -> None:
        self.tools = list(tools)

    async def call(self, name: str, arguments: dict[str, Any]) -> Any:
        tool = next(
            (
                candidate
                for candidate in self.tools
                if candidate.name == name or candidate.name.endswith("/" + name)
            ),
            None,
        )
        if tool is None:
            raise JiraToolError(f"MCP tool not found: {name}")
        result = await tool.ainvoke(arguments)
        if (
            isinstance(result, list)
            and result
            and isinstance(result[0], dict)
            and result[0].get("type") == "text"
        ):
            text = str(result[0].get("text", ""))
            if text.startswith("Error executing tool"):
                raise JiraToolError(text)
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return text
        return result


class JiraMCPClient:
    def __init__(
        self,
        toolkit: JiraToolkit,
        *,
        writes_enabled: bool = False,
        transition_allowlist: dict[str, list[str]] | None = None,
    ) -> None:
        self.toolkit = toolkit
        self.writes_enabled = writes_enabled
        self.transition_allowlist = {
            str(project).upper(): {str(name).casefold() for name in names}
            for project, names in (transition_allowlist or {}).items()
        }

    async def _call(self, name: str, arguments: dict[str, Any]) -> Any:
        try:
            return await self.toolkit.call(name, arguments)
        except JiraError:
            raise
        except Exception as exc:
            raise JiraToolError(f"{name} failed: {exc}") from exc

    def _require_writes(self) -> None:
        if not self.writes_enabled:
            raise JiraWriteDisabled("Jira writes are disabled for this run")

    async def search(self, jql: str, max_results: int = 20) -> list[dict]:
        return await self._call(
            "search_issues", {"jql": jql, "max_results": max_results}
        )

    async def get_issue(
        self, issue_key: str, include_comments: bool = True
    ) -> dict:
        return await self._call(
            "get_issue",
            {"issue_key": issue_key, "include_comments": include_comments},
        )

    async def get_transitions(self, issue_key: str) -> list[dict]:
        return await self._call("get_transitions", {"issue_key": issue_key})

    async def add_comment(self, issue_key: str, body: str) -> dict:
        self._require_writes()
        return await self._call(
            "add_comment", {"issue_key": issue_key, "body": body}
        )

    async def transition(self, issue_key: str, transition_name: str) -> dict:
        self._require_writes()
        project = issue_key.split("-", 1)[0].upper()
        allowed = self.transition_allowlist.get(project, set())
        if transition_name.casefold() not in allowed:
            raise JiraPermissionError(
                f"transition {transition_name!r} is not allowlisted for {project}"
            )
        return await self._call(
            "transition_issue",
            {"issue_key": issue_key, "transition_name": transition_name},
        )

    async def attach_screenshots(
        self, issue_key: str, file_paths: list[str], caption: str = ""
    ) -> dict:
        self._require_writes()
        return await self._call(
            "attach_screenshots",
            {
                "issue_key": issue_key,
                "file_paths": [str(Path(path)) for path in file_paths],
                "caption": caption,
            },
        )

    @classmethod
    async def from_stdio(
        cls,
        command: str,
        args: list[str],
        *,
        env: dict[str, str] | None = None,
        writes_enabled: bool = False,
        transition_allowlist: dict[str, list[str]] | None = None,
    ) -> JiraMCPClient:
        from langchain_mcp_adapters.client import MultiServerMCPClient

        server: dict[str, Any] = {
            "command": command,
            "args": args,
            "transport": "stdio",
        }
        if env:
            server["env"] = env
        client = MultiServerMCPClient({"jira": server})
        tools = await client.get_tools()
        return cls(
            MCPToolkit(tools),
            writes_enabled=writes_enabled,
            transition_allowlist=transition_allowlist,
        )
