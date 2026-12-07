#!/usr/bin/env python3
"""Read-only smoke test for jira-6.0.5-mcp via langchain-mcp-adapters.

Run with an environment that has langchain-mcp-adapters:
  python mcp/jira_6_0_5_mcp/smoke_client.py
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

from langchain_mcp_adapters.client import MultiServerMCPClient

PROJECT = Path(__file__).resolve().parents[2]
SERVER = Path(__file__).resolve().with_name("server.py")
ENV_FILE = Path(os.environ.get("JIRA_ENV_FILE", PROJECT / "jira.env"))
ALLOWED_ROOT = Path(
    os.environ.get("JIRA_MCP_ALLOWED_ROOTS", PROJECT / "artifacts").split(os.pathsep)[0]
)


async def main() -> int:
    client = MultiServerMCPClient(
        {
            "jira": {
                "command": sys.executable,
                "args": [
                    str(SERVER),
                    "--env-file", str(ENV_FILE),
                    "--allowed-root", str(ALLOWED_ROOT),
                ],
                "transport": "stdio",
            }
        }
    )
    tools = await client.get_tools()
    by_name = {tool.name: tool for tool in tools}
    print("tools:", sorted(by_name))

    info = await by_name["get_server_info"].ainvoke({})
    print("server_info:", info)

    issues = await by_name["search_issues"].ainvoke(
        {"jql": "assignee = currentUser() AND resolution = Unresolved ORDER BY updated DESC", "max_results": 2}
    )
    print("search:", json.dumps(issues, ensure_ascii=False))

    transitions = await by_name["get_transitions"].ainvoke({"issue_key": "DEMO-102"})
    print("transitions:", json.dumps(transitions, ensure_ascii=False))
    print("PASS: read-only MCP smoke")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
