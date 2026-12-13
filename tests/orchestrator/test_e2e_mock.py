import asyncio
import hashlib
import json
import subprocess
import threading
from pathlib import Path

import pytest
import yaml
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

import app.orchestrator.runtime as runtime_module
from app.config.loader import load_registry
from app.evaluation.tracing import TracingSession
from app.events.store import EventStore
from app.execution.code_search import CodeSearchOutcome, CodeSearchResult
from app.execution.runtime import CommandResult
from app.knowledge.store import KnowledgeStore
from app.orchestrator.runtime import OrchestratorRuntime
from app.test_runner.runner import TestReport as RunnerTestReport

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
def _connection_env(monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_MODEL", "test-model")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://external.example/v1")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "external-test-token")
    monkeypatch.setenv("INTERNAL_ANTHROPIC_MODEL", "internal-test-model")
    monkeypatch.setenv("INTERNAL_ANTHROPIC_BASE_URL", "https://internal.example/v1")
    monkeypatch.setenv("INTERNAL_ANTHROPIC_AUTH_TOKEN", "internal-test-token")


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
        dev_statuses: list[str | None] | None = None,
        dev_writes: list[str] | None = None,
        plan_statuses: list[str] | None = None,
    ) -> None:
        self.dev_outcomes = list(dev_outcomes or [True])
        self.dev_status = dev_status
        self.dev_statuses = list(dev_statuses or [])
        self.dev_writes = list(dev_writes) if dev_writes is not None else None
        self.plan_statuses = list(plan_statuses or [])
        self.stages: list[str] = []
        self.dev_seen: list[str] = []
        self.commands: list[list[str]] = []
        self.cwds: list[Path] = []

    def run(self, spec, *, cwd: Path, log_path: Path, cancel_event=None):
        stage = "plan" if log_path.parent.name.startswith("plan") else "dev"
        self.stages.append(stage)
        self.commands.append(list(spec.command))
        self.cwds.append(cwd)
        artifact_dir = log_path.parent
        artifact_dir.mkdir(parents=True, exist_ok=True)
        log_path.write_text(f"fake {stage}\n", encoding="utf-8")
        if stage == "plan":
            plan_status = self.plan_statuses.pop(0) if self.plan_statuses else None
            if plan_status == "tool_budget_exceeded":
                return CommandResult(
                    runtime="fake",
                    command=" ".join(spec.command),
                    cwd=str(cwd),
                    status="tool_budget_exceeded",
                    exit_code=None,
                    stdout="",
                    stderr="",
                    duration_ms=1,
                    turns=10,
                    tool_calls=20,
                    cap_hit="max_tool_calls",
                    cost_usd=2.0,
                    cumulative_cost_usd=2.0,
                    session_id="plan-session",
                )
            if plan_status == "budget_exhausted":
                return CommandResult(
                    runtime="fake",
                    command=" ".join(spec.command),
                    cwd=str(cwd),
                    status="failed",
                    exit_code=1,
                    stdout="",
                    stderr="Reached maximum budget",
                    duration_ms=1,
                    turns=10,
                    tool_calls=20,
                    terminal_reason="budget_exhausted",
                    cost_usd=2.0,
                    cumulative_cost_usd=2.0,
                    session_id="plan-session",
                )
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
            dev_status = (
                self.dev_statuses.pop(0)
                if self.dev_statuses
                else self.dev_status
            )
            if dev_status == "tool_budget_exceeded":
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
                    cumulative_cost_usd=1.5,
                    session_id="dev-session",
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
            session_id="plan-session" if stage == "plan" else "dev-session",
        )


class BlockingAgentExecutor:
    def __init__(self) -> None:
        self.started = threading.Event()

    def run(self, spec, *, cwd: Path, log_path: Path, cancel_event=None):
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("blocked agent\n", encoding="utf-8")
        self.started.set()
        while True:
            if cancel_event is not None and cancel_event.wait(0.05):
                break
            if cancel_event is None:
                break
        return CommandResult(
            runtime="fake",
            command=" ".join(spec.command),
            cwd=str(cwd),
            status="cancelled",
            exit_code=-15,
            stdout="",
            stderr="",
            duration_ms=1,
        )


class BlockingTestRunner:
    __test__ = False

    def __init__(self) -> None:
        self.started = threading.Event()

    def run(
        self,
        plan,
        *,
        workspace_root,
        toolchain=None,
        artifacts_dir=None,
        cancel_event=None,
    ):
        self.started.set()
        while True:
            if cancel_event is not None and cancel_event.wait(0.05):
                break
            if cancel_event is None:
                break
        return RunnerTestReport(
            checks=(),
            passed=False,
            blocked=False,
            reason="run stopped by user",
        )


class FakeCodeSearcher:
    def __init__(self) -> None:
        self.calls: list[tuple[Path, list[str]]] = []

    def search(self, repo_path, queries, config, *, project_id=None):
        self.calls.append((Path(repo_path), list(queries)))
        return CodeSearchOutcome(
            status="ok",
            queries=tuple(queries),
            results=(
                CodeSearchResult(
                    file_path="src/app.py",
                    start_line=1,
                    end_line=2,
                    content="RETRY = 0",
                    score=1.0,
                ),
            ),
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
    code_search=None,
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
        code_search=code_search,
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
    routing = next(
        event for event in store.list_events("run-1") if event.type == "routing_resolved"
    )
    assert routing.payload["stages"]["plan"]["agent"] == "claude-code"
    assert routing.payload["stages"]["plan"]["model"] == "test-model"
    assert routing.payload["stages"]["plan"]["internal"] is False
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
    plan_event = next(event for event in finished if event.payload["stage"] == "plan")
    plan_prompt_path = Path(demo["run_dir"]) / plan_event.payload["prompt_ref"]
    plan_prompt = plan_prompt_path.read_text(encoding="utf-8")
    assert "plan.md is the required artifact" in plan_prompt
    assert "at most 0 tool calls" not in plan_prompt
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
    assert "at most 0 tool calls" not in prompt
    assert "Hard checkpoint" in prompt
    assert "dotnet csc" in prompt
    assert "failed.patch" not in prompt
    assert dev_event.payload["prompt_sha256"] == hashlib.sha256(
        prompt.encode("utf-8")
    ).hexdigest()
    assert dev_event.payload["prompt_version"] == "2026-12-13.2"

    test_event = next(
        event for event in store.list_events("run-1") if event.type == "test_finished"
    )
    assert "| app | build | build | passed |" in test_event.payload["report"]
    assert "| app | test | test | passed |" in test_event.payload["report"]


@pytest.mark.asyncio
async def test_plan_prompt_includes_semble_candidates(
    demo: dict, tmp_path: Path
) -> None:
    executor = FakeAgentExecutor()
    searcher = FakeCodeSearcher()
    jira = FakeJira()
    store = EventStore(tmp_path / "events.sqlite")
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp.sqlite")) as saver:
        runtime = build_runtime(
            demo, saver, executor, jira, store, code_search=searcher
        )
        first = await runtime.invoke(
            {
                "key": "DEMO-1",
                "fields": {
                    "project": {"key": "DEMO"},
                    "labels": [],
                    "summary": "demo ticket",
                },
            },
            run_id="run-1",
            run_dir=demo["run_dir"],
        )

    assert first["__interrupt__"][0].value["gate"] == "plan"
    assert searcher.calls
    assert "demo ticket" in searcher.calls[0][1][0]
    plan_event = next(
        event
        for event in store.list_events("run-1")
        if event.type == "attempt_finished" and event.stage == "plan"
    )
    prompt = (Path(demo["run_dir"]) / plan_event.payload["prompt_ref"]).read_text(
        encoding="utf-8"
    )
    assert "## Candidate code (Semble pre-retrieval)" in prompt
    assert "src/app.py:1-2" in prompt
    assert "RETRY = 0" in prompt
    search_event = next(
        event for event in store.list_events("run-1") if event.type == "code_search"
    )
    assert search_event.payload["status"] == "ok"
    assert search_event.payload["files"] == ["src/app.py"]


@pytest.mark.asyncio
async def test_stop_while_plan_runs_ends_blocked_without_a_gate(
    demo: dict, tmp_path: Path
) -> None:
    executor = BlockingAgentExecutor()
    jira = FakeJira()
    store = EventStore(tmp_path / "events.sqlite")
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp.sqlite")) as saver:
        runtime = build_runtime(demo, saver, executor, jira, store)
        task = asyncio.create_task(
            runtime.invoke(
                {"key": "DEMO-1", "fields": {"project": {"key": "DEMO"}, "labels": []}},
                run_id="run-1",
                run_dir=demo["run_dir"],
            )
        )
        assert await asyncio.to_thread(executor.started.wait, 5)
        runtime.request_stop()
        result = await asyncio.wait_for(task, timeout=10)

    assert result["status"] == "blocked"
    events = store.list_events("run-1")
    assert not [event for event in events if event.type == "gate_opened"]
    finished = next(
        event for event in events if event.type == "attempt_finished"
    )
    assert finished.payload["cancelled"] is True
    assert finished.payload["accepted"] is False
    stopped = next(event for event in events if event.type == "run_stopped")
    assert stopped.payload["reason"] == "user_stopped"
    assert (Path(demo["run_dir"]) / "artifacts" / finished.attempt_id / "agent.log").exists()


@pytest.mark.asyncio
async def test_stop_before_first_attempt_skips_the_agent(
    demo: dict, tmp_path: Path
) -> None:
    executor = FakeAgentExecutor()
    jira = FakeJira()
    store = EventStore(tmp_path / "events.sqlite")
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp.sqlite")) as saver:
        runtime = build_runtime(demo, saver, executor, jira, store)
        runtime.request_stop()
        result = await runtime.invoke(
            {"key": "DEMO-1", "fields": {"project": {"key": "DEMO"}, "labels": []}},
            run_id="run-1",
            run_dir=demo["run_dir"],
        )

    assert result["status"] == "blocked"
    events = store.list_events("run-1")
    assert "attempt_started" not in [event.type for event in events]
    assert events[-1].type == "run_stopped"


@pytest.mark.asyncio
async def test_stop_while_test_runs_ends_blocked_without_retry_gate(
    demo: dict, tmp_path: Path
) -> None:
    executor = FakeAgentExecutor()
    test_runner = BlockingTestRunner()
    jira = FakeJira()
    store = EventStore(tmp_path / "events.sqlite")
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp.sqlite")) as saver:
        runtime = build_runtime(
            demo, saver, executor, jira, store, test_runner=test_runner
        )
        first = await runtime.invoke(
            {"key": "DEMO-1", "fields": {"project": {"key": "DEMO"}, "labels": []}},
            run_id="run-1",
            run_dir=demo["run_dir"],
        )
        assert first["__interrupt__"][0].value["gate"] == "plan"

        task = asyncio.create_task(runtime.resume("run-1", {"approved": True}))
        assert await asyncio.to_thread(test_runner.started.wait, 5)
        runtime.request_stop()
        result = await asyncio.wait_for(task, timeout=10)

    assert result["status"] == "blocked"
    events = store.list_events("run-1")
    test_event = next(event for event in events if event.type == "test_finished")
    assert test_event.payload["cancelled"] is True
    assert test_event.payload["accepted"] is False
    assert not [event for event in events if event.type == "gate_opened" and event.payload.get("gate") == "retry"]
    assert events[-1].type == "run_stopped"


def test_plan_prompt_omits_hard_limit_when_unlimited(
    demo: dict, tmp_path: Path
) -> None:
    runtime = build_runtime(demo, None, FakeAgentExecutor(), FakeJira())
    state = {
        "ticket": {"key": "DEMO-1", "summary": "demo", "description": ""},
        "routing": {"stages": {"plan": {"max_tool_calls": 0}}},
        "knowledge": [],
    }

    prompt = runtime._prompt(state, "plan", tmp_path, windows=False)

    assert "at most" not in prompt
    assert "plan.md is the required artifact" in prompt


def test_zero_limits_are_unlimited_in_agent_spec(
    demo: dict, tmp_path: Path
) -> None:
    runtime = build_runtime(demo, None, FakeAgentExecutor(), FakeJira())
    state = {
        "project_id": "DEMO",
        "ticket": {"key": "DEMO-1", "summary": "demo", "description": ""},
        "routing": {
            "sensitive": False,
            "stages": {
                "plan": {
                    "agent": "claude-code",
                    "provider": "anthropic",
                    "model": "test-model",
                    "internal": False,
                    "max_turns": 0,
                    "max_tool_calls": 0,
                    "max_budget_usd": 0,
                }
            },
        },
        "knowledge": [],
    }

    spec, _ = runtime._agent_spec(state, "plan", tmp_path)

    assert spec.max_turns is None
    assert spec.max_tool_calls is None
    assert "--max-budget-usd" not in spec.command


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
    assert result["routing"]["stages"]["plan"]["provider"] == "internal-anthropic"


@pytest.mark.asyncio
async def test_plan_limit_can_continue_same_session_and_workspace(
    demo: dict, tmp_path: Path
) -> None:
    executor = FakeAgentExecutor(plan_statuses=["tool_budget_exceeded"])
    jira = FakeJira()
    store = EventStore(tmp_path / "events.sqlite")
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp.sqlite")) as saver:
        runtime = build_runtime(demo, saver, executor, jira, store)
        first = await runtime.invoke(
            {"key": "DEMO-12", "fields": {"project": {"key": "DEMO"}, "labels": []}},
            run_id="run-12",
            run_dir=demo["run_dir"],
        )
        gate = first["__interrupt__"][0].value
        assert gate["gate"] == "limit"
        assert gate["limit_kind"] == "max_tool_calls"
        assert gate["can_continue"] is True
        first_worktree = first["plan"]["worktree"]

        result = await runtime.resume("run-12", {"action": "continue"})

    assert result["__interrupt__"][0].value["gate"] == "plan"
    assert executor.stages.count("plan") == 2
    assert executor.cwds[0] == executor.cwds[1]
    assert executor.cwds[1] == Path(first_worktree)
    assert "--resume" in executor.commands[1]
    assert "plan-session" in executor.commands[1]
    plan_events = [
        event
        for event in store.list_events("run-12")
        if event.type == "attempt_finished" and event.payload["stage"] == "plan"
    ]
    second_prompt = (
        Path(demo["run_dir"]) / plan_events[-1].payload["prompt_ref"]
    ).read_text(encoding="utf-8")
    assert "continuing the same plan" in second_prompt


@pytest.mark.asyncio
async def test_plan_limit_summary_restart_uses_new_session(
    demo: dict, tmp_path: Path
) -> None:
    executor = FakeAgentExecutor(plan_statuses=["tool_budget_exceeded"])
    jira = FakeJira()
    store = EventStore(tmp_path / "events.sqlite")
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp.sqlite")) as saver:
        runtime = build_runtime(demo, saver, executor, jira, store)
        first = await runtime.invoke(
            {"key": "DEMO-13", "fields": {"project": {"key": "DEMO"}, "labels": []}},
            run_id="run-13",
            run_dir=demo["run_dir"],
        )
        gate = first["__interrupt__"][0].value
        assert gate["gate"] == "limit"
        assert gate["can_restart"] is True

        result = await runtime.resume(
            "run-13", {"action": "restart-summary"}
        )

    assert result["__interrupt__"][0].value["gate"] == "plan"
    assert executor.cwds[0] == executor.cwds[1]
    assert "--resume" not in executor.commands[1]
    plan_events = [
        event
        for event in store.list_events("run-13")
        if event.type == "attempt_finished" and event.payload["stage"] == "plan"
    ]
    second_prompt = (
        Path(demo["run_dir"]) / plan_events[-1].payload["prompt_ref"]
    ).read_text(encoding="utf-8")
    assert "Prior attempt summary" in second_prompt


@pytest.mark.asyncio
async def test_dev_limit_summary_restart_reuses_worktree(
    demo: dict, tmp_path: Path
) -> None:
    executor = FakeAgentExecutor(
        dev_statuses=["tool_budget_exceeded", None],
        dev_writes=["RETRY = 3\n", "RETRY = 4\n"],
    )
    jira = FakeJira()
    store = EventStore(tmp_path / "events.sqlite")
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp.sqlite")) as saver:
        runtime = build_runtime(demo, saver, executor, jira, store)
        await runtime.invoke(
            {"key": "DEMO-16", "fields": {"project": {"key": "DEMO"}, "labels": []}},
            run_id="run-16",
            run_dir=demo["run_dir"],
        )
        first = await runtime.resume("run-16", {"approved": True})
        gate = first["__interrupt__"][0].value
        assert gate["gate"] == "limit"
        assert gate["stage"] == "dev"
        first_worktree = first["dev"]["worktree"]

        result = await runtime.resume(
            "run-16", {"action": "restart-summary"}
        )

    assert result["status"] == "done"
    assert executor.cwds[-1] == Path(first_worktree)
    assert "--resume" not in executor.commands[-1]
    dev_events = [
        event
        for event in store.list_events("run-16")
        if event.type == "attempt_finished" and event.payload["stage"] == "dev"
    ]
    prompt = (
        Path(demo["run_dir"]) / dev_events[-1].payload["prompt_ref"]
    ).read_text(encoding="utf-8")
    assert "Prior attempt summary" in prompt


@pytest.mark.asyncio
async def test_plan_limit_can_terminate(
    demo: dict, tmp_path: Path
) -> None:
    executor = FakeAgentExecutor(plan_statuses=["tool_budget_exceeded"])
    jira = FakeJira()
    store = EventStore(tmp_path / "events.sqlite")
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp.sqlite")) as saver:
        runtime = build_runtime(demo, saver, executor, jira, store)
        first = await runtime.invoke(
            {"key": "DEMO-14", "fields": {"project": {"key": "DEMO"}, "labels": []}},
            run_id="run-14",
            run_dir=demo["run_dir"],
        )
        assert first["__interrupt__"][0].value["gate"] == "limit"
        result = await runtime.resume("run-14", {"action": "abort"})

    assert result["status"] == "blocked"
    assert executor.stages == ["plan"]
    assert store.list_events("run-14")[-1].type == "gate_resolved"


@pytest.mark.asyncio
async def test_plan_budget_limit_uses_limit_gate(
    demo: dict, tmp_path: Path
) -> None:
    executor = FakeAgentExecutor(plan_statuses=["budget_exhausted"])
    jira = FakeJira()
    store = EventStore(tmp_path / "events.sqlite")
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp.sqlite")) as saver:
        runtime = build_runtime(demo, saver, executor, jira, store)
        # The product standard template is unlimited by default; this test
        # exercises the budget gate, so pin a small plan budget locally.
        runtime.templates["standard"]["stages"]["plan"]["max_budget_usd"] = 5
        first = await runtime.invoke(
            {"key": "DEMO-15", "fields": {"project": {"key": "DEMO"}, "labels": []}},
            run_id="run-15",
            run_dir=demo["run_dir"],
        )
        gate = first["__interrupt__"][0].value
        assert gate["gate"] == "limit"
        assert gate["limit_kind"] == "budget"
        assert gate["cost_usd"] == 2.0
        assert gate["can_continue"] is True
        assert gate["next_limits"]["max_budget_usd"] == 5

        result = await runtime.resume("run-15", {"action": "continue"})

    assert result["__interrupt__"][0].value["gate"] == "plan"
    assert "--resume" in executor.commands[1]
    budget_index = executor.commands[1].index("--max-budget-usd")
    assert executor.commands[1][budget_index + 1] == "5"


@pytest.mark.asyncio
async def test_session_stage_override_reaches_routing(
    demo: dict, tmp_path: Path
) -> None:
    executor = FakeAgentExecutor()
    jira = FakeJira()
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp.sqlite")) as saver:
        runtime = build_runtime(demo, saver, executor, jira)
        first = await runtime.invoke(
            {
                "key": "DEMO-3",
                "fields": {"project": {"key": "DEMO"}, "labels": []},
            },
            run_id="run-3",
            run_dir=demo["run_dir"],
            template_override="standard",
            stage_overrides={
                "plan": {"model": "session-model"},
                "dev": {"agent": "dsh"},
            },
        )

    assert first["__interrupt__"]
    assert first["routing"]["stages"]["plan"]["model"] == "session-model"
    assert first["routing"]["stages"]["plan"]["base_url_env"] == "ANTHROPIC_BASE_URL"
    assert first["routing"]["stages"]["dev"]["agent"] == "dsh"
    assert first["routing"]["stages"]["dev"]["provider"] == "automodel"
    assert first["routing"]["stage_overrides"]["plan"]["model"] == "session-model"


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
    assert gate["gate"] == "limit"
    assert gate["limit_kind"] == "max_tool_calls"
    assert gate["options"] == ["continue", "restart-summary", "abort"]
    assert gate["can_continue"] is True
    assert gate["can_restart"] is True
    assert first["dev"]["accepted"] is False
    assert "limit_exceeded" in first["dev"]["reason"]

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
