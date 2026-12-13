from pathlib import Path

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from app.orchestrator.graph import GraphDeps, build_graph


class FakeDeps:
    def __init__(
        self,
        *,
        plan_accepted: bool = True,
        dev_outcomes: list[bool] | None = None,
        test_accepted: bool = True,
        test_outcomes: list[bool] | None = None,
    ) -> None:
        self.calls: list[str] = []
        self.plan_accepted = plan_accepted
        self.dev_outcomes = list(dev_outcomes or [True])
        self.test_accepted = test_accepted
        self.test_outcomes = (
            list(test_outcomes) if test_outcomes is not None else None
        )

    def ingest(self, state):
        self.calls.append("ingest")
        return {"status": "ingested"}

    def route(self, state):
        self.calls.append("route")
        return {"routing": {"template": "standard"}}

    def plan(self, state):
        self.calls.append("plan")
        return {
            "plan": {"accepted": self.plan_accepted, "content": "# Plan"},
            "status": "planned" if self.plan_accepted else "plan_failed",
        }

    def dev(self, state):
        self.calls.append("dev")
        accepted = self.dev_outcomes.pop(0) if self.dev_outcomes else True
        return {
            "dev": {"accepted": accepted, "reason": "ok" if accepted else "dirty"},
            "pending_retry": {}
            if accepted
            else {"stage": "dev", "reason": "dirty", "attempt_id": "a2"},
            "status": "dev_done" if accepted else "waiting_retry",
        }

    def test(self, state):
        self.calls.append("test")
        accepted = (
            self.test_outcomes.pop(0)
            if self.test_outcomes
            else self.test_accepted
        )
        return {
            "test": {"accepted": accepted},
            "pending_retry": {}
            if accepted
            else {
                "stage": "test",
                "reason": "failed",
                "attempt_id": "a3",
                "retry_modes": ["fix-in-dev", "retry"],
                "default_mode": "fix-in-dev",
            },
            "status": "test_done" if accepted else "waiting_retry",
        }

    def jira_sync(self, state):
        self.calls.append("jira_sync")
        return {"jira": {"synced": True}, "status": "jira_done"}

    def retrospect(self, state):
        self.calls.append("retrospect")
        return {"knowledge": [], "status": "retrospect_done"}


def deps(fake: FakeDeps) -> GraphDeps:
    return GraphDeps(
        ingest=fake.ingest,
        route=fake.route,
        plan=fake.plan,
        dev=fake.dev,
        test=fake.test,
        jira_sync=fake.jira_sync,
        retrospect=fake.retrospect,
    )


def invoke(db: Path, fake: FakeDeps, *, resume=None):
    initial = {"run_id": "run-1", "ticket": {"key": "DEMO-1"}}
    with SqliteSaver.from_conn_string(str(db)) as saver:
        graph = build_graph(deps(fake), saver)
        config = {"configurable": {"thread_id": "run-1"}}
        if resume is None:
            return graph.invoke(initial, config)
        if not graph.get_state(config).values:
            graph.invoke(initial, config)
        return graph.invoke(Command(resume=resume), config)


class StoppedDeps(FakeDeps):
    def __init__(self, stage: str) -> None:
        super().__init__()
        self.stop_stage = stage

    def _stopped(self, key: str) -> dict:
        return {
            key: {"accepted": True},
            "stopped": True,
            "status": "blocked",
        }

    def plan(self, state):
        if self.stop_stage == "plan":
            self.calls.append("plan")
            return self._stopped("plan")
        return super().plan(state)

    def dev(self, state):
        if self.stop_stage == "dev":
            self.calls.append("dev")
            return self._stopped("dev")
        return super().dev(state)

    def test(self, state):
        if self.stop_stage == "test":
            self.calls.append("test")
            return self._stopped("test")
        return super().test(state)


@pytest.mark.parametrize("stage", ["plan", "dev", "test"])
def test_stopped_stage_routes_directly_to_blocked(
    tmp_path: Path, stage: str
) -> None:
    fake = StoppedDeps(stage)

    result = invoke(
        tmp_path / "cp.sqlite",
        fake,
        resume=None if stage == "plan" else {"approved": True},
    )

    assert result["status"] == "blocked"
    assert not result.get("__interrupt__")
    assert "jira_sync" not in fake.calls
    assert "retrospect" not in fake.calls
    if stage == "plan":
        assert "dev" not in fake.calls
    if stage in ("plan", "dev"):
        assert "test" not in fake.calls


def test_graph_stops_at_plan_gate(tmp_path: Path) -> None:
    fake = FakeDeps()

    result = invoke(tmp_path / "cp.sqlite", fake)

    assert result["__interrupt__"]
    assert result["__interrupt__"][0].value["gate"] == "plan"
    assert fake.calls == ["ingest", "route", "plan"]
    assert result["plan"]["content"] == "# Plan"


def test_approval_resumes_through_test_and_finish(tmp_path: Path) -> None:
    fake = FakeDeps()

    result = invoke(tmp_path / "cp.sqlite", fake, resume={"approved": True})

    assert result["status"] == "done"
    assert fake.calls == [
        "ingest",
        "route",
        "plan",
        "dev",
        "test",
        "jira_sync",
        "retrospect",
    ]


def test_rejected_plan_blocks_without_running_dev(tmp_path: Path) -> None:
    fake = FakeDeps()

    result = invoke(tmp_path / "cp.sqlite", fake, resume={"approved": False})

    assert result["status"] == "blocked"
    assert "dev" not in fake.calls
    assert "test" not in fake.calls


def test_failed_dev_goes_to_retry_gate_without_running_test(tmp_path: Path) -> None:
    fake = FakeDeps(dev_outcomes=[False])

    result = invoke(tmp_path / "cp.sqlite", fake, resume={"approved": True})

    assert result["__interrupt__"]
    assert result["__interrupt__"][0].value["gate"] == "retry"
    assert result["__interrupt__"][0].value["stage"] == "dev"
    assert "test" not in fake.calls
    assert "test" not in result


def test_retry_reruns_dev_then_continues(tmp_path: Path) -> None:
    fake = FakeDeps(dev_outcomes=[False, True])
    db = tmp_path / "cp.sqlite"
    first = invoke(db, fake, resume={"approved": True})
    assert first["__interrupt__"][0].value["gate"] == "retry"

    result = invoke(db, fake, resume={"action": "retry"})

    assert result["status"] == "done"
    assert fake.calls.count("dev") == 2
    assert "test" in fake.calls


def test_test_failure_can_route_back_to_dev(tmp_path: Path) -> None:
    fake = FakeDeps(test_outcomes=[False, True])
    db = tmp_path / "cp.sqlite"
    first = invoke(db, fake, resume={"approved": True})
    gate = first["__interrupt__"][0].value
    assert gate["gate"] == "retry"
    assert gate["stage"] == "test"
    assert gate["retry_modes"] == ["fix-in-dev", "retry"]
    assert gate["default_mode"] == "fix-in-dev"

    result = invoke(db, fake, resume={"action": "retry", "mode": "fix-in-dev"})

    assert result["status"] == "done"
    assert fake.calls.count("dev") == 2
    assert fake.calls.count("test") == 2
    assert fake.calls[-2:] == ["jira_sync", "retrospect"]


def test_test_failure_retry_reruns_test_only(tmp_path: Path) -> None:
    fake = FakeDeps(test_outcomes=[False, True])
    db = tmp_path / "cp.sqlite"
    invoke(db, fake, resume={"approved": True})

    result = invoke(db, fake, resume={"action": "retry", "mode": "retry"})

    assert result["status"] == "done"
    assert fake.calls.count("dev") == 1
    assert fake.calls.count("test") == 2


def test_abort_retry_blocks_without_running_test(tmp_path: Path) -> None:
    fake = FakeDeps(dev_outcomes=[False])
    db = tmp_path / "cp.sqlite"
    invoke(db, fake, resume={"approved": True})

    result = invoke(db, fake, resume={"action": "abort"})

    assert result["status"] == "blocked"
    assert "test" not in fake.calls


def test_checkpoint_resumes_in_a_new_graph_instance(tmp_path: Path) -> None:
    db = tmp_path / "cp.sqlite"
    fake = FakeDeps(dev_outcomes=[False, True])
    first = invoke(db, fake, resume={"approved": True})
    assert first["__interrupt__"][0].value["gate"] == "retry"

    second = invoke(db, fake, resume={"action": "retry"})

    assert second["status"] == "done"
    assert "test" in fake.calls
