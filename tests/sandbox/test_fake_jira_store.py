import json
from pathlib import Path

import pytest

from sandbox.fake_jira.store import FakeJiraError, FakeJiraStore


def make_store(tmp_path: Path) -> FakeJiraStore:
    issues = {
        "DEMO-101": {
            "key": "DEMO-101",
            "summary": "demo issue",
            "description": "fix the retry limit",
            "labels": [],
            "project": {"key": "DEMO", "name": "Demo"},
            "status": "Open",
            "issue_type": "Bug",
        }
    }
    issues_file = tmp_path / "issues.json"
    issues_file.write_text(json.dumps(issues), encoding="utf-8")
    return FakeJiraStore(
        tmp_path / "state",
        issues_file=issues_file,
        transition_allowlist={"DEMO": ["Resolve Issue"]},
    )


def test_get_issue_and_comments(tmp_path: Path) -> None:
    store = make_store(tmp_path)

    issue = store.get_issue("DEMO-101")
    assert issue["key"] == "DEMO-101"
    assert issue["summary"] == "demo issue"
    assert issue["comments"] == []

    without_comments = store.get_issue("DEMO-101", include_comments=False)
    assert "comments" not in without_comments

    comment = store.add_comment("DEMO-101", "hello sandbox")
    assert comment["id"]
    assert store.get_issue("DEMO-101")["comments"][-1]["body"] == "hello sandbox"

    writes = (tmp_path / "state" / "writes.jsonl").read_text(encoding="utf-8")
    assert '"tool": "add_comment"' in writes


def test_transition_updates_status_and_enforces_allowlist(tmp_path: Path) -> None:
    store = make_store(tmp_path)

    assert [item["name"] for item in store.get_transitions("DEMO-101")] == [
        "Resolve Issue"
    ]

    result = store.transition_issue("DEMO-101", "Resolve Issue")
    assert result["ok"] is True
    assert store.get_issue("DEMO-101")["status"] == "Resolved"

    with pytest.raises(FakeJiraError):
        store.transition_issue("DEMO-101", "Close Issue")
