import hashlib
import json
import subprocess
from pathlib import Path

import pytest
import yaml
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from app.config.loader import load_registry
from app.evaluation.tracing import TracingSession
from app.events.store import EventStore
from app.execution.runtime import CommandResult
from app.knowledge.store import KnowledgeStore
from app.orchestrator.runtime import OrchestratorRuntime

TEMPLATES = Path(__file__).resolve().parents[2] / "templates"


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


class FakeAgentExecutor:
    def __init__(self, dev_outcomes: list[bool] | None = None) -> None:
        self.dev_outcomes = list(dev_outcomes or [True])
        self.stages: list[str] = []

    def run(self, spec, *, cwd: Path, log_path: Path, cancel_event=None):
        stage = "plan" if log_path.parent.name.startswith("plan") else "dev"
        self.stages.append(stage)
        artifact_dir = log_path.parent
        artifact_dir.mkdir(parents=True, exist_ok=True)
        log_path.write_text(f"fake {stage}\n", encoding="utf-8")
        if stage == "plan":
            (artifact_dir / "plan.md").write_text("# Plan\n\nImplement it.\n", encoding="utf-8")
            manifest = {
                "run_id": "run-1",
                "attempt_id": "plan",
                "stage": "plan",
                "result_commit": None,
                "artifacts": {"plan.md": "plan.md"},
            }
            (artifact_dir / "manifest.json").write_text(
                json.dumps(manifest), encoding="utf-8"
            )
        else:
            (artifact_dir / "diff_summary.md").write_text(
                "# Diff\n", encoding="utf-8"
            )
            (cwd / "src" / "app.py").write_text("RETRY = 3\n", encoding="utf-8")
            accepted = self.dev_outcomes.pop(0) if self.dev_outcomes else True
            result_commit = None
            if accepted:
                git(cwd, "add", "-A")
                git(cwd, "commit", "--no-verify", "-m", "dev: implement")
                result_commit = git(cwd, "rev-parse", "HEAD")
            manifest = {
                "run_id": "run-1",
                "attempt_id": "dev",
                "stage": "dev",
                "result_commit": result_commit,
                "artifacts": {"diff_summary.md": "diff_summary.md"},
            }
            (artifact_dir / "manifest.json").write_text(
                json.dumps(manifest), encoding="utf-8"
            )
        return CommandResult(
            runtime="fake",
            command=" ".join(spec.command),
            cwd=str(cwd),
            status="success",
            exit_code=0,
            stdout="",
            stderr="",
            duration_ms=1,
        )


class FakeJira:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    async def add_comment(self, issue_key: str, body: str):
        self.calls.append(("add_comment", {"issue_key": issue_key, "body": body}))
        return {"id": "51505"}

    async def transition(self, issue_key: str, name: str):
        self.calls.append(("transition", {"issue_key": issue_key, "name": name}))
        return {"ok": True}

    async def attach_screenshots(self, issue_key: str, paths, caption=""):
        self.calls.append(("attach_screenshots", {"issue_key": issue_key}))
        return {"attachments": []}


@pytest.fixture()
def demo(tmp_path: Path) -> dict:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.email", "test@example.local")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "commit.gpgsign", "false")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("RETRY = 0\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "--no-verify", "-m", "base")

    config = {
        "projects": {
            "DEMO": {
                "jira_projects": ["DEMO"],
                "repo_path": str(repo),
                "vcs": "git",
                "workspace_root": str(tmp_path / "worktrees"),
                "components": {
                    "app": {
                        "path": ".",
                        "runtime": "wsl",
                        "build": [
                            {"name": "build", "command": "true", "required": True}
                        ],
                        "tests": [
                            {"name": "test", "command": "true", "required": True}
                        ],
                        "screenshots": {
                            "enabled": True,
                            "pages": ["http://localhost:3000/inventory"],
                        },
                    }
                },
                "test_matrix": {"mode": "all", "fallback": "all"},
            }
        }
    }
    projects_path = tmp_path / "projects.yaml"
    projects_path.write_text(
        yaml.safe_dump(config, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return {
        "repo": repo,
        "projects_path": projects_path,
        "registry": load_registry(projects_path),
        "workspace_root": tmp_path / "worktrees",
        "run_dir": tmp_path / "run",
    }


def build_runtime(
    demo: dict,
    saver,
    executor: FakeAgentExecutor,
    jira: FakeJira,
    event_store: EventStore | None = None,
    knowledge_store: KnowledgeStore | None = None,
    tracer: TracingSession | None = None,
    screenshot_evidence=None,
):
    return OrchestratorRuntime(
        registry=demo["registry"],
        projects_path=demo["projects_path"],
        repo_paths={"DEMO": demo["repo"]},
        workspace_root=demo["workspace_root"],
        jira=jira,
        executor=executor,
        checkpointer=saver,
        templates_dir=TEMPLATES,
        event_store=event_store,
        knowledge_store=knowledge_store,
        tracer=tracer,
        screenshot_evidence=screenshot_evidence,
    )


@pytest.mark.asyncio
async def test_mock_run_end_to_end(demo: dict, tmp_path: Path) -> None:
    executor = FakeAgentExecutor()
    jira = FakeJira()
    store = EventStore(tmp_path / "events.sqlite")
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp.sqlite")) as saver:
        runtime = build_runtime(demo, saver, executor, jira, store)
        first = await runtime.invoke(
            {"key": "DEMO-1", "fields": {"project": {"key": "DEMO"}, "labels": []}},
            run_id="run-1",
            run_dir=demo["run_dir"],
        )
        assert first["__interrupt__"][0].value["gate"] == "plan"

        result = await runtime.resume("run-1", {"approved": True})

    assert result["status"] == "done"
    event_types = [event.type for event in store.list_events("run-1")]
    assert "project_resolved" in event_types
    assert "routing_resolved" in event_types
    assert event_types.count("attempt_finished") == 2
    assert "test_finished" in event_types
    assert "jira_sync" in event_types
    assert event_types.count("gate_opened") == 1
    assert event_types.count("gate_resolved") == 1
    gate = next(event for event in store.list_events("run-1") if event.type == "gate_opened")
    assert gate.payload["gate"] == "plan"
    assert result["dev"]["accepted"] is True
    assert result["test"]["accepted"] is True
    assert [call[0] for call in jira.calls] == ["add_comment", "transition"]
    assert "DEMO-1" in jira.calls[0][1]["body"]

    finished = [event for event in store.list_events("run-1") if event.type == "attempt_finished"]
    dev_event = next(event for event in finished if event.payload["stage"] == "dev")
    prompt_path = Path(demo["run_dir"]) / dev_event.payload["prompt_ref"]
    prompt = prompt_path.read_text(encoding="utf-8")
    assert "Implement the approved plan" in prompt
    assert "Plan:\n# Plan" in prompt
    assert dev_event.payload["prompt_sha256"] == hashlib.sha256(
        prompt.encode("utf-8")
    ).hexdigest()
    assert dev_event.payload["prompt_version"] == "2026-12-07.1"


@pytest.mark.asyncio
async def test_security_ticket_resolves_to_internal_template(
    demo: dict, tmp_path: Path
) -> None:
    executor = FakeAgentExecutor()
    jira = FakeJira()
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp.sqlite")) as saver:
        runtime = build_runtime(demo, saver, executor, jira)
        first = await runtime.invoke(
            {
                "key": "DEMO-2",
                "fields": {
                    "project": {"key": "DEMO"},
                    "labels": ["security"],
                },
            },
            run_id="run-2",
            run_dir=demo["run_dir"],
        )
        result = await runtime.resume("run-2", {"approved": True})

    assert first["__interrupt__"]
    assert result["routing"]["template"] == "security"
    assert result["routing"]["all_internal"] is True
    assert result["routing"]["external_entries"] == []


@pytest.mark.asyncio
async def test_run_records_knowledge_provenance_and_spans(
    demo: dict, tmp_path: Path
) -> None:
    executor = FakeAgentExecutor()
    jira = FakeJira()
    store = EventStore(tmp_path / "events.sqlite")
    knowledge = KnowledgeStore(tmp_path / "knowledge.sqlite")
    entry = knowledge.add(
        project_id="DEMO",
        content="app 模块修改后必须跑 build 和 test。",
        provenance={"ticket_key": "DEMO-0"},
    )
    knowledge.accept(entry.id)
    tracer = TracingSession(tmp_path / "spans.jsonl")
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp.sqlite")) as saver:
        runtime = build_runtime(
            demo,
            saver,
            executor,
            jira,
            store,
            knowledge_store=knowledge,
            tracer=tracer,
        )
        await runtime.invoke(
            {
                "key": "DEMO-4",
                "fields": {
                    "project": {"key": "DEMO"},
                    "labels": [],
                    "summary": "app 修改 build",
                },
            },
            run_id="run-4",
            run_dir=demo["run_dir"],
        )
        result = await runtime.resume("run-4", {"approved": True})
    tracer.shutdown()

    assert result["status"] == "done"
    events = store.list_events("run-4")
    retrieved = [event for event in events if event.type == "knowledge_retrieved"]
    assert retrieved and retrieved[0].payload["count"] == 1
    attempt_events = [event for event in events if event.type == "attempt_finished"]
    assert all(event.payload["knowledge_refs"] == 1 for event in attempt_events)
    proposals = knowledge.list_entries("DEMO", status="proposed")
    assert proposals and proposals[-1].ticket_key == "DEMO-4"

    span_names = [json.loads(line)["name"] for line in (tmp_path / "spans.jsonl").read_text().splitlines()]
    assert "run.command" in span_names
    assert "human_gate" in span_names
    assert "attempt" in span_names
    assert "jira_sync" in span_names


class FakeScreenshotEvidence:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.calls: list[tuple[str, list[str]]] = []

    async def capture_and_attach(self, issue_key, pages, artifacts_dir, caption=""):
        self.calls.append((issue_key, list(pages)))
        path = Path(artifacts_dir) / "page-1.png"
        path.write_bytes(b"png")
        return {
            "records": [
                {
                    "page": pages[0],
                    "path": str(path),
                    "attachment_id": "32400",
                }
            ]
        }


@pytest.mark.asyncio
async def test_test_stage_captures_and_attaches_screenshots(
    demo: dict, tmp_path: Path
) -> None:
    executor = FakeAgentExecutor()
    jira = FakeJira()
    store = EventStore(tmp_path / "events.sqlite")
    evidence = FakeScreenshotEvidence(tmp_path)
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp.sqlite")) as saver:
        runtime = build_runtime(
            demo, saver, executor, jira, store, screenshot_evidence=evidence
        )
        await runtime.invoke(
            {"key": "DEMO-5", "fields": {"project": {"key": "DEMO"}, "labels": []}},
            run_id="run-5",
            run_dir=demo["run_dir"],
        )
        result = await runtime.resume("run-5", {"approved": True})

    assert evidence.calls == [
        ("DEMO-5", ["http://localhost:3000/inventory"])
    ]
    assert result["test"]["screenshots"][0]["attachment_id"] == "32400"
    events = store.list_events("run-5")
    captured = [event for event in events if event.type == "screenshots_captured"]
    assert captured and captured[0].payload["count"] == 1
    jira_sync = [event for event in events if event.type == "jira_sync"][0]
    assert jira_sync.payload["attachments"] == ["32400"]


@pytest.mark.asyncio
async def test_failed_dev_retry_starts_from_accepted_snapshot(
    demo: dict, tmp_path: Path
) -> None:
    executor = FakeAgentExecutor(dev_outcomes=[False, True])
    jira = FakeJira()
    store = EventStore(tmp_path / "events.sqlite")
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp.sqlite")) as saver:
        runtime = build_runtime(demo, saver, executor, jira, store)
        await runtime.invoke(
            {"key": "DEMO-3", "fields": {"project": {"key": "DEMO"}, "labels": []}},
            run_id="run-3",
            run_dir=demo["run_dir"],
        )
        first = await runtime.resume("run-3", {"approved": True})
        assert first["__interrupt__"][0].value["gate"] == "retry"
        assert first["dev"]["accepted"] is False

        result = await runtime.resume("run-3", {"action": "retry"})

    assert result["status"] == "done"
    gates = [event for event in store.list_events("run-3") if event.type == "gate_opened"]
    assert [event.payload["gate"] for event in gates] == ["plan", "retry"]
    assert executor.stages.count("dev") == 2
    assert result["test"]["accepted"] is True
