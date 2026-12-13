import json
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

from app.config.models import Runtime
from app.execution.attempt import (
    AgentRunSpec,
    AttemptRunner,
    AttemptSpec,
    SubprocessAgentExecutor,
)
from app.execution.git_workspace import GitWorkspace
from app.execution.runtime import CommandResult
from app.test_runner.planner import ComponentPlan, PlannedCheck, TestPlan
from app.test_runner.runner import TestRunner


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "-b", "main")
    git(path, "config", "user.email", "test@example.local")
    git(path, "config", "user.name", "Test")
    git(path, "config", "commit.gpgsign", "false")
    (path / "src").mkdir()
    (path / "src" / "app.py").write_text("RETRY = 0\n", encoding="utf-8")
    git(path, "add", "-A")
    git(path, "commit", "--no-verify", "-m", "base")
    return path


@pytest.fixture()
def base_commit(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD")


class FakeExecutor:
    def __init__(self, behavior: str, artifact_dir: Path) -> None:
        self.behavior = behavior
        self.artifact_dir = artifact_dir
        self.seen: list[str] = []

    def run(self, spec, *, cwd: Path, log_path: Path, cancel_event=None):
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("fake agent\n", encoding="utf-8")
        self.seen.append((cwd / "src" / "app.py").read_text(encoding="utf-8"))
        if self.behavior == "fail":
            return CommandResult(
                runtime="fake",
                command="fake",
                cwd=str(cwd),
                status="failed",
                exit_code=1,
                stdout="",
                stderr="boom",
                duration_ms=1,
            )
        if self.behavior == "budget":
            (cwd / "src" / "app.py").write_text("RETRY = 3\n", encoding="utf-8")
            return CommandResult(
                runtime="fake",
                command="fake",
                cwd=str(cwd),
                status="tool_budget_exceeded",
                exit_code=None,
                stdout="",
                stderr="",
                duration_ms=1,
                turns=30,
                tool_calls=40,
                cap_hit="max_tool_calls",
                cost_usd=1.25,
                cumulative_cost_usd=1.25,
                session_id="session-1",
            )
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
        if self.behavior not in ("missing",):
            (self.artifact_dir / "diff_summary.md").write_text(
                "# Diff\n", encoding="utf-8"
            )
            (self.artifact_dir / "plan.md").write_text("# Plan\n", encoding="utf-8")
        (cwd / "src" / "app.py").write_text("RETRY = 3\n", encoding="utf-8")
        if self.behavior != "dirty":
            git(cwd, "add", "-A")
            git(cwd, "commit", "--no-verify", "-m", "fake: change")
        result_commit = git(cwd, "rev-parse", "HEAD")
        if self.behavior == "mismatch":
            result_commit = "deadbeef"
        manifest = {
            "run_id": "run-1",
            "attempt_id": "a1",
            "stage": "dev",
            "base_commit": spec.base_commit if hasattr(spec, "base_commit") else None,
            "result_commit": result_commit,
            "artifacts": {
                "diff_summary.md": "diff_summary.md",
                "plan.md": "plan.md",
            },
        }
        (self.artifact_dir / "manifest.json").write_text(
            json.dumps(manifest), encoding="utf-8"
        )
        return CommandResult(
            runtime="fake",
            command="fake",
            cwd=str(cwd),
            status="success",
            exit_code=0,
            stdout="",
            stderr="",
            duration_ms=1,
        )


def make_spec(
    repo: Path,
    base_commit: str,
    tmp_path: Path,
    *,
    stage: str = "dev",
    required: list[str] | None = None,
    test_plan: TestPlan | None = None,
    initial_patch: str | None = None,
    cancel_event: threading.Event | None = None,
) -> AttemptSpec:
    artifact_dir = tmp_path / "artifacts" / "a1"
    return AttemptSpec(
        run_id="run-1",
        attempt_id="a1",
        stage=stage,
        base_commit=base_commit,
        agent=AgentRunSpec(command=["true"]),
        artifact_dir=artifact_dir,
        required_artifacts=required if required is not None else ["diff_summary.md"],
        test_plan=test_plan,
        initial_patch=initial_patch,
        cancel_event=cancel_event,
    )


def make_runner(repo: Path, tmp_path: Path, behavior: str) -> AttemptRunner:
    return AttemptRunner(
        GitWorkspace(repo, tmp_path / "worktrees"),
        executor=FakeExecutor(behavior, tmp_path / "artifacts" / "a1"),
    )


def test_good_attempt_is_accepted(repo: Path, base_commit: str, tmp_path: Path) -> None:
    result = make_runner(repo, tmp_path, "good").run(
        make_spec(repo, base_commit, tmp_path)
    )

    assert result.accepted is True
    assert result.result_commit
    assert result.result_commit != base_commit
    assert result.manifest
    assert (Path(result.worktree_path) / "src" / "app.py").read_text(
        encoding="utf-8"
    ) == "RETRY = 3\n"


def test_dirty_attempt_is_rejected(repo: Path, base_commit: str, tmp_path: Path) -> None:
    result = make_runner(repo, tmp_path, "dirty").run(
        make_spec(repo, base_commit, tmp_path)
    )

    assert result.accepted is False
    assert "dirty worktree" in result.reason


def test_missing_artifact_is_rejected(
    repo: Path, base_commit: str, tmp_path: Path
) -> None:
    result = make_runner(repo, tmp_path, "missing").run(
        make_spec(repo, base_commit, tmp_path)
    )

    assert result.accepted is False
    assert "missing artifact" in result.reason


def test_failed_agent_is_rejected(repo: Path, base_commit: str, tmp_path: Path) -> None:
    result = make_runner(repo, tmp_path, "fail").run(
        make_spec(repo, base_commit, tmp_path)
    )

    assert result.accepted is False
    assert "agent" in result.reason


def test_tool_budget_stop_checkpoints_patch_and_manifest(
    repo: Path, base_commit: str, tmp_path: Path
) -> None:
    artifact_dir = tmp_path / "artifacts" / "a1"
    runner = AttemptRunner(
        GitWorkspace(repo, tmp_path / "worktrees"),
        executor=FakeExecutor("budget", artifact_dir),
        synthesize_manifest=True,
    )

    result = runner.run(make_spec(repo, base_commit, tmp_path))

    assert result.accepted is False
    assert result.failure_class == "dev_tool_budget_exceeded"
    assert "limit_exceeded" in result.reason
    assert result.limit_kind == "max_tool_calls"
    assert result.cap_hit == "max_tool_calls"
    assert result.limit_kind == "max_tool_calls"
    assert result.session_id == "session-1"
    assert result.resumable is True
    assert result.limit_summary_ref == "artifacts/a1/limit_summary.md"
    assert (artifact_dir / "limit_summary.md").exists()
    assert result.tool_calls == 40
    assert result.turns == 30
    assert result.cost_usd == 1.25

    patch = (artifact_dir / "failed.patch").read_text(encoding="utf-8")
    assert "+RETRY = 3" in patch
    assert (artifact_dir / "failed_diff.md").exists()
    failure = json.loads(
        (artifact_dir / "failure.json").read_text(encoding="utf-8")
    )
    assert failure["classes"][0] == "dev_tool_budget_exceeded"
    assert failure["tool_calls"] == 40
    assert failure["checkpoint_commit"]

    # The harness checkpoint commits the agent's leftover edits, so the
    # attempt cannot end budget-exhausted, dirty, and without a manifest.
    status = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=result.worktree_path,
        capture_output=True,
        text=True,
        check=True,
    )
    assert status.stdout.strip() == ""
    assert result.result_commit != base_commit
    assert (artifact_dir / "manifest.json").exists()


def test_resumed_attempt_reuses_worktree_and_uses_cost_delta(
    repo: Path, base_commit: str, tmp_path: Path
) -> None:
    first_artifact = tmp_path / "artifacts" / "a1"
    first = AttemptRunner(
        GitWorkspace(repo, tmp_path / "worktrees"),
        executor=FakeExecutor("budget", first_artifact),
        synthesize_manifest=True,
    ).run(make_spec(repo, base_commit, tmp_path))

    class ResumeExecutor:
        def run(self, spec, *, cwd: Path, log_path: Path, cancel_event=None):
            log_path.write_text("resumed\n", encoding="utf-8")
            head = git(cwd, "rev-parse", "HEAD")
            (log_path.parent / "manifest.json").write_text(
                json.dumps(
                    {
                        "run_id": "run-1",
                        "attempt_id": "a2",
                        "stage": "dev",
                        "result_commit": head,
                        "artifacts": {},
                    }
                ),
                encoding="utf-8",
            )
            return CommandResult(
                runtime="wsl",
                command="resume",
                cwd=str(cwd),
                status="success",
                exit_code=0,
                stdout="",
                stderr="",
                duration_ms=1,
                cost_usd=3.0,
                cumulative_cost_usd=3.0,
                session_id="session-1",
            )

    second_artifact = tmp_path / "artifacts" / "a2"
    second = AttemptRunner(
        GitWorkspace(repo, tmp_path / "worktrees"),
        executor=ResumeExecutor(),
    ).run(
        AttemptSpec(
            run_id="run-1",
            attempt_id="a2",
            stage="dev",
            base_commit=base_commit,
            agent=AgentRunSpec(
                command=["true"], runtime="wsl", resume_session_id="session-1"
            ),
            artifact_dir=second_artifact,
            required_artifacts=[],
            resume_worktree=first.worktree_path,
            resume_worktree_branch=first.worktree_branch,
            prior_cumulative_cost_usd=1.25,
            cost_is_session_cumulative=True,
        )
    )

    assert second.accepted is True
    assert second.worktree_path == first.worktree_path
    assert second.cost_usd == pytest.approx(1.75)
    assert second.cumulative_cost_usd == pytest.approx(3.0)
    assert not (tmp_path / "worktrees" / "a2").exists()


def test_mismatched_result_commit_is_rejected(
    repo: Path, base_commit: str, tmp_path: Path
) -> None:
    result = make_runner(repo, tmp_path, "mismatch").run(
        make_spec(repo, base_commit, tmp_path)
    )

    assert result.accepted is False
    assert "result_commit" in result.reason


def test_test_plan_runs_after_accept(repo: Path, base_commit: str, tmp_path: Path) -> None:
    check = PlannedCheck(
        component="c",
        phase="test",
        name="smoke",
        cwd=None,
        command="true",
        required=True,
        timeout_sec=10,
        requires=(),
    )
    test_plan = TestPlan(
        components=(
            ComponentPlan(
                name="c",
                path=".",
                runtime=Runtime.wsl,
                run_tests=True,
                checks=(check,),
            ),
        ),
        reason="test",
    )
    result = make_runner(repo, tmp_path, "good").run(
        make_spec(repo, base_commit, tmp_path, test_plan=test_plan)
    )

    assert result.accepted is True
    assert result.test_report is not None
    assert result.test_report.passed is True


def test_failed_test_plan_rejects_attempt(
    repo: Path, base_commit: str, tmp_path: Path
) -> None:
    check = PlannedCheck(
        component="c",
        phase="test",
        name="smoke",
        cwd=None,
        command="false",
        required=True,
        timeout_sec=10,
        requires=(),
    )
    test_plan = TestPlan(
        components=(
            ComponentPlan(
                name="c",
                path=".",
                runtime=Runtime.wsl,
                run_tests=True,
                checks=(check,),
            ),
        ),
        reason="test",
    )
    result = make_runner(repo, tmp_path, "good").run(
        make_spec(repo, base_commit, tmp_path, test_plan=test_plan)
    )

    assert result.accepted is False
    assert "tests failed" in result.reason


@pytest.mark.skipif(shutil.which("cmd.exe") is None, reason="cmd.exe unavailable")
def test_windows_dsh_executor_runs_through_cmd(tmp_path: Path) -> None:
    result = SubprocessAgentExecutor().run(
        AgentRunSpec(command=["echo", "hello"], runtime="windows-dsh"),
        cwd=Path("/mnt/d/agent-worktrees"),
        log_path=tmp_path / "dsh.log",
    )

    assert result.status == "success"
    assert "hello" in result.stdout
    assert result.runtime == "windows-dsh"


def test_continue_from_patch_applies_diff_before_the_agent(
    repo: Path, base_commit: str, tmp_path: Path
) -> None:
    workspace = GitWorkspace(repo, tmp_path / "worktrees")
    source = workspace.prepare("source", base_commit)
    (source.path / "src" / "app.py").write_text("RETRY = 3\n", encoding="utf-8")
    workspace.stage_all(source)
    patch = workspace.diff_staged(source)

    artifact_dir = tmp_path / "artifacts" / "a1"
    executor = FakeExecutor("good", artifact_dir)
    runner = AttemptRunner(
        GitWorkspace(repo, tmp_path / "worktrees"),
        executor=executor,
    )

    result = runner.run(
        make_spec(repo, base_commit, tmp_path, initial_patch=patch)
    )

    assert result.accepted is True
    assert executor.seen == ["RETRY = 3\n"]


def test_patch_apply_failure_is_explicit_and_skips_the_agent(
    repo: Path, base_commit: str, tmp_path: Path
) -> None:
    class ExplodingExecutor:
        def run(self, spec, *, cwd: Path, log_path: Path, cancel_event=None):
            raise AssertionError("agent must not run when the patch is invalid")

    artifact_dir = tmp_path / "artifacts" / "a1"
    runner = AttemptRunner(
        GitWorkspace(repo, tmp_path / "worktrees"),
        executor=ExplodingExecutor(),
    )

    result = runner.run(
        make_spec(repo, base_commit, tmp_path, initial_patch="not a patch")
    )

    assert result.accepted is False
    assert result.failure_class == "patch_apply_failed"
    assert "patch_apply_failed" in result.reason
    failure = json.loads(
        (artifact_dir / "failure.json").read_text(encoding="utf-8")
    )
    assert failure["classes"] == ["patch_apply_failed"]
    assert (artifact_dir / "failed.patch").read_text(encoding="utf-8") == "not a patch"


def test_plan_stage_does_not_require_a_commit(
    repo: Path, base_commit: str, tmp_path: Path
) -> None:
    class PlanExecutor(FakeExecutor):
        def run(self, spec, *, cwd: Path, log_path: Path, cancel_event=None):
            self.artifact_dir.mkdir(parents=True, exist_ok=True)
            (self.artifact_dir / "plan.md").write_text("# Plan\n", encoding="utf-8")
            (self.artifact_dir / "manifest.json").write_text(
                json.dumps(
                    {
                        "run_id": "run-1",
                        "attempt_id": "a1",
                        "stage": "plan",
                        "result_commit": None,
                        "artifacts": {"plan.md": "plan.md"},
                    }
                ),
                encoding="utf-8",
            )
            return CommandResult(
                runtime="fake",
                command="fake",
                cwd=str(cwd),
                status="success",
                exit_code=0,
                stdout="",
                stderr="",
                duration_ms=1,
            )

    runner = AttemptRunner(
        GitWorkspace(repo, tmp_path / "worktrees"),
        executor=PlanExecutor("plan", tmp_path / "artifacts" / "a1"),
    )
    result = runner.run(
        make_spec(repo, base_commit, tmp_path, stage="plan", required=["plan.md"])
    )

    assert result.accepted is True
    assert result.result_commit == base_commit


def test_cancel_event_reaches_executor_and_marks_attempt_cancelled(
    repo: Path, base_commit: str, tmp_path: Path
) -> None:
    cancel_event = threading.Event()

    class CancelExecutor:
        def __init__(self) -> None:
            self.seen: threading.Event | None = None

        def run(self, spec, *, cwd: Path, log_path: Path, cancel_event=None):
            self.seen = cancel_event
            assert cancel_event is not None
            cancel_event.set()
            return CommandResult(
                runtime="fake",
                command="fake",
                cwd=str(cwd),
                status="cancelled",
                exit_code=-15,
                stdout="",
                stderr="",
                duration_ms=1,
            )

    executor = CancelExecutor()
    runner = AttemptRunner(
        GitWorkspace(repo, tmp_path / "worktrees"),
        executor=executor,
    )

    result = runner.run(
        make_spec(repo, base_commit, tmp_path, cancel_event=cancel_event)
    )

    assert executor.seen is cancel_event
    assert result.accepted is False
    assert result.cancelled is True
    assert result.failure_class == "agent_cancelled"
    assert "agent cancelled" in result.reason
    assert result.limit_kind is None
    assert (tmp_path / "artifacts" / "a1" / "failed.patch").exists()


def test_late_cancel_overrides_a_successful_agent_result(
    repo: Path, base_commit: str, tmp_path: Path
) -> None:
    cancel_event = threading.Event()

    class LateStopExecutor(FakeExecutor):
        def run(self, spec, *, cwd: Path, log_path: Path, cancel_event=None):
            result = super().run(
                spec, cwd=cwd, log_path=log_path, cancel_event=cancel_event
            )
            assert cancel_event is not None
            cancel_event.set()
            return result

    runner = AttemptRunner(
        GitWorkspace(repo, tmp_path / "worktrees"),
        executor=LateStopExecutor("good", tmp_path / "artifacts" / "a1"),
    )

    result = runner.run(
        make_spec(repo, base_commit, tmp_path, cancel_event=cancel_event)
    )

    assert result.accepted is False
    assert result.cancelled is True
    assert result.failure_class == "agent_cancelled"
    assert "agent cancelled" in result.reason
