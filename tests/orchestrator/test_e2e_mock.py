import hashlib
import json
import subprocess
from pathlib import Path

import pytest
import yaml
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

import app.orchestrator.runtime as runtime_module
from app.config.loader import load_registry
from app.evaluation.tracing import TracingSession
from app.events.store import EventStore
from app.execution.runtime import CommandResult
from app.knowledge.store import KnowledgeStore
from app.orchestrator.runtime import OrchestratorRuntime

TEMPLATES = Path(__file__).resolve().parents[2] / "templates"

PLAN_MD = (
    "# Plan\n\n"
    "## Objective and scope\n\n"
    "Implement the demo change.\n\n"
    "## Files to change\n\n"
    "- src/app.py\n\n"
    "## Required changes\n\n"
    "Change RETRY from 0 to 3.\n\n"
    "## Build and acceptance\n\n"
    "Run `msbuild Demo.csproj /p:Configuration=Debug`.\n"
    "Acceptance case: RETRY equals 3.\n"
)


@pytest.fixture(autouse=True)
def _standard_model_env(monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_MODEL", "test-model")


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


class FakeAgentExecutor:
    def __init__(
        self,
        dev_outcomes: list[bool] | None = None,
        dev_status: str | None = None,
        dev_writes: list[str] | None = None,
    ) -> None:
        self.dev_outcomes = list(dev_outcomes or [True])
        self.dev_status = dev_status
        self.dev_writes = list(dev_writes) if dev_writes is not None else None
        self.stages: list[str] = []
        self.dev_seen: list[str] = []

    def run(self, spec, *, cwd: Path, log_path: Path, cancel_event=None):
        stage = "plan" if log_path.parent.name.startswith("plan") else "dev"
        self.stages.append(stage)
        artifact_dir = log_path.parent
        artifact_dir.mkdir(parents=True, exist_ok=True)
        log_path.write_text(f"fake {stage}\n", encoding="utf-8")
        if stage == "plan":
            (artifact_dir / "plan.md").write_text(PLAN_MD, encoding="utf-8")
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
            self.dev_seen.append((cwd / "src" / "app.py").read_text())
            content = (
                self.dev_writes.pop(0)
                if self.dev_writes
                else "RETRY = 3\n"
            )
            (cwd / "src" / "app.py").write_text(content, encoding="utf-8")
            if self.dev_status == "tool_budget_exceeded":
                return CommandResult(
                    runtime="fake",
                    command=" ".join(spec.command),
                    cwd=str(cwd),
                    status="tool_budget_exceeded",
                    exit_code=None,
                    stdout="",
                    stderr="",
                    duration_ms=1,
                    turns=30,
                    tool_calls=40,
                    cap_hit="max_tool_calls",
                    cost_usd=1.5,
                )
            (artifact_dir / "diff_summary.md").write_text(
                "# Diff\n", encoding="utf-8"
            )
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
    test_runner=None,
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
        test_runner=test_runner,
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
    review = next(
        event for event in store.list_events("run-1") if event.type == "review_request"
    )
    assert review.payload["gate"] == "plan"
    assert review.payload["message"] == "计划已就绪，批准后进入 dev。"
    assert review.payload["gate_seq"] == gate.seq
    assert result["dev"]["accepted"] is True
    assert result["test"]["accepted"] is True
    assert [call[0] for call in jira.calls] == ["add_comment", "transition"]
    assert "DEMO-1" in jira.calls[0][1]["body"]

    finished = [event for event in store.list_events("run-1") if event.type == "attempt_finished"]
    dev_event = next(event for event in finished if event.payload["stage"] == "dev")
    prompt_path = Path(demo["run_dir"]) / dev_event.payload["prompt_ref"]
    prompt = prompt_path.read_text(encoding="utf-8")
    assert "Implement only the approved file changes" in prompt
    assert "Dev brief" in prompt
    assert "Implement the demo change." in prompt
    assert "Change RETRY from 0 to 3." in prompt
    assert "Build and acceptance" not in prompt
    assert "msbuild" not in prompt
    assert "Acceptance case" not in prompt
    assert "Do not build or test. The test stage owns build and verification." in prompt
    assert "Dev is complete only after:" in prompt
    assert "at most 40 tool calls" in prompt
    assert "Hard checkpoint" in prompt
    assert "dotnet csc" in prompt
    assert "failed.patch" not in prompt
    assert dev_event.payload["prompt_sha256"] == hashlib.sha256(
        prompt.encode("utf-8")
    ).hexdigest()
    assert dev_event.payload["prompt_version"] == "2026-12-11.4"

    test_event = next(
        event for event in store.list_events("run-1") if event.type == "test_finished"
    )
    assert "| app | build | build | passed |" in test_event.payload["report"]
    assert "| app | test | test | passed |" in test_event.payload["report"]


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


@pytest.mark.asyncio
async def test_dev_tool_budget_stop_emits_event_and_preserves_patch(
    demo: dict, tmp_path: Path
) -> None:
    executor = FakeAgentExecutor(dev_status="tool_budget_exceeded")
    jira = FakeJira()
    store = EventStore(tmp_path / "events.sqlite")
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp.sqlite")) as saver:
        runtime = build_runtime(demo, saver, executor, jira, store)
        await runtime.invoke(
            {"key": "DEMO-6", "fields": {"project": {"key": "DEMO"}, "labels": []}},
            run_id="run-6",
            run_dir=demo["run_dir"],
        )
        first = await runtime.resume("run-6", {"approved": True})

    gate = first["__interrupt__"][0].value
    assert gate["gate"] == "retry"
    assert gate["default_mode"] == "continue-from-patch"
    assert "continue-from-patch" in gate["retry_modes"]
    assert gate["diff_summary"] and "RETRY = 3" in gate["diff_summary"]
    assert first["dev"]["accepted"] is False
    assert "dev_tool_budget_exceeded" in first["dev"]["reason"]

    events = store.list_events("run-6")
    budget_events = [event for event in events if event.type == "dev_tool_budget_exceeded"]
    assert budget_events
    assert budget_events[0].payload["cap_hit"] == "max_tool_calls"
    assert budget_events[0].payload["tool_calls"] == 40
    assert budget_events[0].payload["cost_usd"] == 1.5

    dev_event = next(
        event
        for event in events
        if event.type == "attempt_finished" and event.payload["stage"] == "dev"
    )
    assert dev_event.payload["failure_class"] == "dev_tool_budget_exceeded"
    patch_path = Path(demo["run_dir"]) / dev_event.payload["failed_patch_ref"]
    assert patch_path.exists()
    assert "+RETRY = 3" in patch_path.read_text(encoding="utf-8")
    assert (patch_path.parent / "failure.json").exists()
    assert first["dev"]["result_commit"] != first["dev"]["base_commit"]


@pytest.mark.asyncio
async def test_dev_retry_continues_from_failed_patch(
    demo: dict, tmp_path: Path
) -> None:
    executor = FakeAgentExecutor(dev_outcomes=[False, True])
    jira = FakeJira()
    store = EventStore(tmp_path / "events.sqlite")
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp.sqlite")) as saver:
        runtime = build_runtime(demo, saver, executor, jira, store)
        await runtime.invoke(
            {"key": "DEMO-8", "fields": {"project": {"key": "DEMO"}, "labels": []}},
            run_id="run-8",
            run_dir=demo["run_dir"],
        )
        first = await runtime.resume("run-8", {"approved": True})
        gate = first["__interrupt__"][0].value
        assert gate["gate"] == "retry"
        assert "continue-from-patch" in gate["retry_modes"]
        assert gate["diff_summary"] and "RETRY = 3" in gate["diff_summary"]

        result = await runtime.resume(
            "run-8", {"action": "retry", "mode": "continue-from-patch"}
        )

    assert result["status"] == "done"
    assert result["dev"]["accepted"] is True
    assert executor.dev_seen == ["RETRY = 0\n", "RETRY = 3\n"]

    dev_events = [
        event
        for event in store.list_events("run-8")
        if event.type == "attempt_finished" and event.payload["stage"] == "dev"
    ]
    second_prompt = (
        Path(demo["run_dir"]) / dev_events[1].payload["prompt_ref"]
    ).read_text(encoding="utf-8")
    assert "already applied" in second_prompt


@pytest.mark.asyncio
async def test_test_failure_can_be_fixed_in_dev(
    demo: dict, tmp_path: Path
) -> None:
    """Real test command: fails on RETRY=3, passes only after the rework commit."""
    config = yaml.safe_load(demo["projects_path"].read_text(encoding="utf-8"))
    config["projects"]["DEMO"]["components"]["app"]["tests"][0]["command"] = (
        "grep -q 'RETRY = 4' src/app.py"
    )
    projects_path = tmp_path / "projects-failing-test.yaml"
    projects_path.write_text(
        yaml.safe_dump(config, sort_keys=False), encoding="utf-8"
    )
    failing_demo = {
        **demo,
        "projects_path": projects_path,
        "registry": load_registry(projects_path),
    }

    executor = FakeAgentExecutor(dev_writes=["RETRY = 3\n", "RETRY = 4\n"])
    jira = FakeJira()
    store = EventStore(tmp_path / "events.sqlite")
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp.sqlite")) as saver:
        runtime = build_runtime(failing_demo, saver, executor, jira, store)
        await runtime.invoke(
            {"key": "DEMO-9", "fields": {"project": {"key": "DEMO"}, "labels": []}},
            run_id="run-9",
            run_dir=demo["run_dir"],
        )
        first = await runtime.resume("run-9", {"approved": True})
        gate = first["__interrupt__"][0].value
        assert gate["gate"] == "retry"
        assert gate["stage"] == "test"
        assert gate["retry_modes"] == ["fix-in-dev", "retry"]
        assert gate["default_mode"] == "fix-in-dev"
        assert "required check failed: app:test" in gate["failure_summary"]
        assert gate["failed_checks"][0]["name"] == "test"
        assert gate["report_ref"].endswith("test_report.md")
        report_path = Path(demo["run_dir"]) / gate["report_ref"]
        assert report_path.exists()
        assert "| app | test | test | failed |" in report_path.read_text(
            encoding="utf-8"
        )

        result = await runtime.resume(
            "run-9", {"action": "retry", "mode": "fix-in-dev"}
        )

    assert result["status"] == "done"
    assert result["test"]["accepted"] is True
    assert executor.dev_seen == ["RETRY = 0\n", "RETRY = 3\n"]
    events = store.list_events("run-9")
    test_events = [event for event in events if event.type == "test_finished"]
    assert [event.payload["accepted"] for event in test_events] == [False, True]

    dev_events = [
        event
        for event in events
        if event.type == "attempt_finished" and event.payload["stage"] == "dev"
    ]
    assert len(dev_events) == 2
    second_prompt = (
        Path(demo["run_dir"]) / dev_events[1].payload["prompt_ref"]
    ).read_text(encoding="utf-8")
    assert "test stage failed" in second_prompt
    assert "required check failed: app:test" in second_prompt
    assert "Failed checks:" in second_prompt


def _routed_state(runtime: OrchestratorRuntime, key: str = "DEMO-7") -> dict:
    ticket = {
        "key": key,
        "fields": {"project": {"key": "DEMO"}, "labels": []},
    }
    state = {"run_id": "run-spec", "project_id": "DEMO", "ticket": ticket}
    state.update(runtime._route(state))
    return state


def test_dev_agent_spec_pins_effort_and_denies_broad_tools(
    demo: dict, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_MODEL", "test-model")
    runtime = build_runtime(demo, None, FakeAgentExecutor(), FakeJira())
    state = _routed_state(runtime)

    spec, prompt = runtime._agent_spec(state, "dev", tmp_path / "dev-artifacts")

    command = spec.command
    settings = json.loads(
        Path(command[command.index("--settings") + 1]).read_text(encoding="utf-8")
    )
    deny = settings["permissions"]["deny"]
    assert "Bash(find /:*)" in deny
    assert "Bash(grep -rn:*)" in deny
    assert "Bash(dotnet:*)" in deny
    assert "Read(./**/*.min.js)" in deny
    assert command[command.index("--effort") + 1] == "medium"
    assert "authoritative" in prompt
    assert spec.windows_git_shim is False


def test_plan_agent_spec_has_explicit_effort_without_dev_denies(
    demo: dict, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_MODEL", "test-model")
    runtime = build_runtime(demo, None, FakeAgentExecutor(), FakeJira())
    state = _routed_state(runtime)

    spec, _ = runtime._agent_spec(state, "plan", tmp_path / "plan-artifacts")

    command = spec.command
    settings = json.loads(
        Path(command[command.index("--settings") + 1]).read_text(encoding="utf-8")
    )
    assert settings == {}
    assert command[command.index("--effort") + 1] == "medium"


def test_windows_git_shim_applies_to_plan_and_dev(
    demo: dict, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_MODEL", "test-model")
    fake_git = tmp_path / "fake-git"
    fake_git.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n", encoding="utf-8")
    fake_git.chmod(0o755)
    monkeypatch.setattr(runtime_module, "WINDOWS_GIT", str(fake_git))

    runtime = build_runtime(demo, None, FakeAgentExecutor(), FakeJira())
    state = _routed_state(runtime)
    runtime.repo_paths["DEMO"] = Path("/mnt/e/demo-project")

    for stage in ("plan", "dev"):
        spec, _ = runtime._agent_spec(state, stage, tmp_path / stage)
        assert spec.windows_git_shim is True
        shim_dir = Path(spec.env["PATH"].split(":")[0])
        shim = shim_dir / "git"
        assert shim.exists()
        assert str(fake_git) in shim.read_text(encoding="utf-8")
        converted = subprocess.run(
            [str(shim), "/mnt/d/demo"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        assert "D:/demo" in converted
