import pytest

from app.jira.client import (
    JiraMCPClient,
    JiraPermissionError,
    JiraToolError,
    JiraWriteDisabled,
)


class FakeToolkit:
    def __init__(self, responses=None, error: Exception | None = None) -> None:
        self.responses = responses or {}
        self.error = error
        self.calls: list[tuple[str, dict]] = []

    async def call(self, name: str, arguments: dict):
        self.calls.append((name, arguments))
        if self.error:
            raise self.error
        return self.responses.get(name, {"ok": True})


@pytest.mark.asyncio
async def test_search_and_get_issue_are_read_only() -> None:
    toolkit = FakeToolkit(responses={"search_issues": [{"key": "DEMO-1"}]})
    client = JiraMCPClient(toolkit)

    issues = await client.search("project = DEMO", max_results=5)
    issue = await client.get_issue("DEMO-1")

    assert issues == [{"key": "DEMO-1"}]
    assert issue == {"ok": True}
    assert toolkit.calls == [
        ("search_issues", {"jql": "project = DEMO", "max_results": 5}),
        ("get_issue", {"issue_key": "DEMO-1", "include_comments": True}),
    ]


@pytest.mark.asyncio
async def test_get_transitions_is_read_only() -> None:
    toolkit = FakeToolkit(responses={"get_transitions": [{"id": "4", "name": "开始进行"}]})
    client = JiraMCPClient(toolkit)

    transitions = await client.get_transitions("DEMO-1")

    assert transitions == [{"id": "4", "name": "开始进行"}]


@pytest.mark.asyncio
async def test_add_comment_is_denied_by_default() -> None:
    client = JiraMCPClient(FakeToolkit())

    with pytest.raises(JiraWriteDisabled):
        await client.add_comment("DEMO-1", "done")


@pytest.mark.asyncio
async def test_add_comment_works_when_writes_enabled() -> None:
    toolkit = FakeToolkit(responses={"add_comment": {"id": "51505"}})
    client = JiraMCPClient(toolkit, writes_enabled=True)

    result = await client.add_comment("DEMO-1", "done")

    assert result == {"id": "51505"}
    assert toolkit.calls == [
        ("add_comment", {"issue_key": "DEMO-1", "body": "done"})
    ]


@pytest.mark.asyncio
async def test_transition_requires_allowlist_entry() -> None:
    toolkit = FakeToolkit()
    client = JiraMCPClient(
        toolkit,
        writes_enabled=True,
        transition_allowlist={"DEMO": ["开始进行"]},
    )

    result = await client.transition("DEMO-1", "开始进行")

    assert result == {"ok": True}
    assert toolkit.calls == [
        ("transition_issue", {"issue_key": "DEMO-1", "transition_name": "开始进行"})
    ]


@pytest.mark.asyncio
async def test_transition_denied_when_not_allowlisted() -> None:
    client = JiraMCPClient(
        FakeToolkit(),
        writes_enabled=True,
        transition_allowlist={"DEMO": ["开始进行"]},
    )

    with pytest.raises(JiraPermissionError, match="not allowlisted"):
        await client.transition("DEMO-1", "关闭问题")


@pytest.mark.asyncio
async def test_transition_denied_for_unknown_project() -> None:
    client = JiraMCPClient(
        FakeToolkit(),
        writes_enabled=True,
        transition_allowlist={"DEMO": ["开始进行"]},
    )

    with pytest.raises(JiraPermissionError, match="not allowlisted"):
        await client.transition("OTHER-1", "开始进行")


@pytest.mark.asyncio
async def test_attach_screenshots_requires_writes() -> None:
    client = JiraMCPClient(FakeToolkit())

    with pytest.raises(JiraWriteDisabled):
        await client.attach_screenshots("DEMO-1", ["/tmp/a.png"])


@pytest.mark.asyncio
async def test_attach_screenshots_calls_tool() -> None:
    toolkit = FakeToolkit(responses={"attach_screenshots": {"attachments": ["1"]}})
    client = JiraMCPClient(toolkit, writes_enabled=True)

    result = await client.attach_screenshots(
        "DEMO-1", ["/tmp/a.png", "/tmp/b.png"], caption="evidence"
    )

    assert result == {"attachments": ["1"]}
    assert toolkit.calls == [
        (
            "attach_screenshots",
            {
                "issue_key": "DEMO-1",
                "file_paths": ["/tmp/a.png", "/tmp/b.png"],
                "caption": "evidence",
            },
        )
    ]


@pytest.mark.asyncio
async def test_tool_errors_are_wrapped() -> None:
    client = JiraMCPClient(FakeToolkit(error=RuntimeError("connection refused")))

    with pytest.raises(JiraToolError, match="search_issues"):
        await client.search("project = DEMO")
