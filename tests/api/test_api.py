from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.context import AppContext, InvalidAction
from app.api.main import create_app
from app.events.store import EventBus, EventStore
from app.knowledge.store import KnowledgeStore


class FakeController:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[tuple[str, dict]] = []

    async def start(
        self,
        ticket_key: str,
        *,
        template: str | None = None,
        stage_overrides: dict | None = None,
    ) -> dict:
        self.calls.append(
            (
                "start",
                {
                    "ticket_key": ticket_key,
                    "template": template,
                    "stage_overrides": stage_overrides,
                },
            )
        )
        if self.error:
            raise self.error
        return {"run_id": ticket_key, "status": "routed", "interrupt": []}

    async def approve(self, run_id: str, decision: dict | None = None) -> None:
        self.calls.append(("approve", {"run_id": run_id, "decision": decision}))
        if self.error:
            raise self.error

    async def reject(self, run_id: str) -> None:
        self.calls.append(("reject", {"run_id": run_id}))
        if self.error:
            raise self.error

    async def retry(self, run_id: str, decision: dict | None = None) -> None:
        self.calls.append(("retry", {"run_id": run_id, "decision": decision}))
        if self.error:
            raise self.error

    async def limit_continue(
        self, run_id: str, decision: dict | None = None
    ) -> None:
        self.calls.append(
            ("limit-continue", {"run_id": run_id, "decision": decision})
        )
        if self.error:
            raise self.error

    async def limit_restart(
        self, run_id: str, decision: dict | None = None
    ) -> None:
        self.calls.append(
            ("limit-restart", {"run_id": run_id, "decision": decision})
        )
        if self.error:
            raise self.error

    async def abort(self, run_id: str) -> None:
        self.calls.append(("abort", {"run_id": run_id}))
        if self.error:
            raise self.error

    async def stop(self, run_id: str) -> None:
        self.calls.append(("stop", {"run_id": run_id}))
        if self.error:
            raise self.error


@pytest.fixture()
def client(tmp_path: Path):
    store = EventStore(tmp_path / "events.sqlite")
    controller = FakeController()
    app = create_app(
        AppContext(
            store=store,
            bus=EventBus(store),
            controller=controller,
        )
    )
    return TestClient(app), store, controller


def test_health_still_works(client) -> None:
    test_client, _, _ = client

    assert test_client.get("/health").json() == {"status": "ok"}


def test_start_run_calls_controller(client) -> None:
    test_client, _, controller = client

    response = test_client.post("/runs", json={"ticket_key": "DEMO-101"})

    assert response.status_code == 200
    assert response.json()["run_id"] == "DEMO-101"
    assert controller.calls[-1] == (
        "start",
        {
            "ticket_key": "DEMO-101",
            "template": None,
            "stage_overrides": None,
        },
    )


def test_list_and_get_runs(client) -> None:
    test_client, store, _ = client
    store.append("run-1", "routing_resolved", {"template": "standard", "sensitive": False})
    store.append("run-1", "attempt_started", {"stage": "dev"}, stage="dev")
    store.append("run-2", "routing_resolved", {"template": "security", "sensitive": True})

    runs = test_client.get("/runs").json()
    detail = test_client.get("/runs/run-1").json()

    assert [run["run_id"] for run in runs] == ["run-2", "run-1"]
    assert detail["run_id"] == "run-1"
    assert detail["template"] == "standard"
    assert detail["stage"] == "dev"
    assert detail["status"] == "in_progress"


def test_run_summary_exposes_project_id(client) -> None:
    test_client, store, _ = client
    store.append("run-1", "project_resolved", {"project_id": "JMC_SELF"})
    store.append("run-1", "project_resolved", {"project_id": "   "})
    store.append("run-2", "routing_resolved", {"template": "standard"})

    runs = test_client.get("/runs").json()
    detail = test_client.get("/runs/run-1").json()
    runs_by_id = {run["run_id"]: run for run in runs}

    assert detail["project_id"] == "JMC_SELF"
    assert runs_by_id["run-1"]["project_id"] == "JMC_SELF"
    assert runs_by_id["run-2"]["project_id"] is None


def test_run_detail_marks_failed_attempt_waiting_retry(client) -> None:
    test_client, store, _ = client
    store.append("run-1", "attempt_finished", {"stage": "dev", "accepted": False}, stage="dev")

    detail = test_client.get("/runs/run-1").json()

    assert detail["status"] == "waiting_retry"
    assert detail["stage"] == "dev"


def test_unknown_run_returns_404(client) -> None:
    test_client, _, _ = client

    assert test_client.get("/runs/missing").status_code == 404
    assert test_client.get("/runs/missing/events").status_code == 404


def test_gate_and_session_events_update_run_status(client) -> None:
    test_client, store, _ = client
    store.append("run-1", "session_created", {"ticket_key": "DEMO-1"})
    assert test_client.get("/runs/run-1").json()["status"] == "starting"

    store.append(
        "run-1", "attempt_finished", {"stage": "plan", "accepted": True}, stage="plan"
    )
    store.append("run-1", "gate_opened", {"gate": "plan"}, stage="plan")
    assert test_client.get("/runs/run-1").json()["status"] == "planned"

    store.append(
        "run-1", "gate_resolved", {"action": "approve", "approved": True}, stage="plan"
    )
    assert test_client.get("/runs/run-1").json()["status"] == "in_progress"

    store.append(
        "run-1", "attempt_finished", {"stage": "dev", "accepted": False}, stage="dev"
    )
    store.append(
        "run-1", "gate_opened", {"gate": "retry", "stage": "dev"}, stage="dev"
    )
    assert test_client.get("/runs/run-1").json()["status"] == "waiting_retry"

    store.append(
        "run-1",
        "gate_opened",
        {"gate": "limit", "stage": "plan", "limit_kind": "budget"},
        stage="plan",
    )
    assert test_client.get("/runs/run-1").json()["status"] == "waiting_limit"

    store.append("run-1", "run_stop_requested", {"stage": "plan"}, stage="plan")
    assert test_client.get("/runs/run-1").json()["status"] == "stopping"

    store.append(
        "run-1",
        "attempt_finished",
        {"stage": "plan", "accepted": False, "cancelled": True},
        stage="plan",
    )
    assert test_client.get("/runs/run-1").json()["status"] == "stopping"

    store.append(
        "run-1",
        "run_stopped",
        {"stage": "plan", "agent_terminated": True},
        stage="plan",
    )
    assert test_client.get("/runs/run-1").json()["status"] == "blocked"

    store.append("run-1", "session_failed", {"reason": "jira unavailable"})
    assert test_client.get("/runs/run-1").json()["status"] == "blocked"


def test_sse_stream_resumes_from_last_event_id(client) -> None:
    test_client, store, _ = client
    store.append("run-1", "one")
    store.append("run-1", "two")

    with test_client.stream(
        "GET", "/runs/run-1/events", headers={"Last-Event-ID": "1"}
    ) as response:
        lines = response.iter_lines()
        first = next(lines)
        second = next(lines)

    assert first == "id: 2"
    assert second.startswith("event: two")
    response.close()


@pytest.mark.parametrize(
    "action",
    [
        "approve",
        "reject",
        "retry",
        "abort",
        "stop",
        "limit-continue",
        "limit-restart",
    ],
)
def test_action_calls_controller(client, action: str) -> None:
    test_client, store, controller = client
    store.append("run-1", "attempt_started", {"stage": "dev"}, stage="dev")
    body = {"action": action}
    if action == "approve":
        body["decision"] = {"approved": True}

    response = test_client.post("/runs/run-1/actions", json=body)

    assert response.status_code == 200
    assert controller.calls[-1][0] == action
    assert controller.calls[-1][1]["run_id"] == "run-1"


def test_limit_action_appends_a_review_decision_message(client) -> None:
    test_client, store, _ = client
    gate = store.append(
        "run-1",
        "gate_opened",
        {"gate": "limit", "stage": "plan", "limit_kind": "budget"},
        stage="plan",
    )

    response = test_client.post(
        "/runs/run-1/actions", json={"action": "limit-continue"}
    )

    assert response.status_code == 200
    decision = next(
        event for event in store.list_events("run-1") if event.type == "review_decision"
    )
    assert decision.payload["action"] == "limit-continue"
    assert decision.payload["gate"] == "limit"
    assert decision.payload["gate_seq"] == gate.seq
    assert decision.payload["message"] == "人工选择继续当前 agent 会话。"


def test_action_appends_a_review_decision_message(client) -> None:
    test_client, store, _ = client
    gate = store.append(
        "run-1",
        "gate_opened",
        {"gate": "plan", "stage": "plan"},
        stage="plan",
    )

    response = test_client.post(
        "/runs/run-1/actions",
        json={"action": "approve", "decision": {"approved": True}},
    )

    assert response.status_code == 200
    decision = next(
        event for event in store.list_events("run-1") if event.type == "review_decision"
    )
    assert decision.payload["action"] == "approve"
    assert decision.payload["gate_seq"] == gate.seq
    assert decision.payload["message"] == "人工已批准计划。"


def test_invalid_action_is_rejected_without_calling_controller(client) -> None:
    test_client, _, controller = client

    response = test_client.post("/runs/run-1/actions", json={"action": "explode"})

    assert response.status_code == 422
    assert controller.calls == []


def test_action_on_unknown_run_returns_404(client) -> None:
    test_client, _, controller = client

    response = test_client.post("/runs/missing/actions", json={"action": "abort"})

    assert response.status_code == 404
    assert controller.calls == []


def test_controller_conflict_returns_409(client) -> None:
    test_client, store, _ = client
    store.append("run-1", "attempt_started", {"stage": "dev"}, stage="dev")
    test_client.app.state.context.controller.error = InvalidAction("not at a gate")

    response = test_client.post("/runs/run-1/actions", json={"action": "approve"})

    assert response.status_code == 409
    assert "not at a gate" in response.json()["detail"]


def test_scorecard_reads_run_spans(tmp_path: Path) -> None:
    store = EventStore(tmp_path / "events.sqlite")
    store.append("run-1", "attempt_started", {"stage": "dev"}, stage="dev")
    span_dir = tmp_path / "runs" / "run-1"
    span_dir.mkdir(parents=True)
    (span_dir / "spans.jsonl").write_text(
        '{"name": "attempt", "duration_ms": 12.5, '
        '"attributes": {"stage": "dev", "accepted": true, "cost_usd": 0.1}}\n'
        '{"name": "human_gate", "attributes": {"stage": "plan", "approved": true}}\n',
        encoding="utf-8",
    )
    app = create_app(
        AppContext(
            store=store,
            bus=EventBus(store),
            runs_root=tmp_path / "runs",
        )
    )

    response = TestClient(app).get("/runs/run-1/scorecard")

    assert response.status_code == 200
    assert response.json()["available"] is True
    assert response.json()["attempts"] == 1
    assert response.json()["by_stage"]["dev"]["accepted"] == 1


def test_scorecard_missing_spans_is_marked_unavailable(client) -> None:
    test_client, store, _ = client
    store.append("run-1", "attempt_started", {"stage": "dev"}, stage="dev")

    response = test_client.get("/runs/run-1/scorecard")

    assert response.status_code == 200
    assert response.json() == {"available": False, "run_id": "run-1"}


class FakeChat:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []

    async def reply(self, run_id: str, message: str, context: dict) -> dict:
        self.calls.append((run_id, message, context))
        return {
            "reply": "测试阶段通过了。",
            "status": "success",
            "error": None,
            "model": "test-model",
        }


def test_chat_message_appends_user_and_assistant_events(tmp_path: Path) -> None:
    store = EventStore(tmp_path / "events.sqlite")
    store.append("run-1", "test_finished", {"accepted": True}, stage="test")
    chat = FakeChat()
    app = create_app(
        AppContext(
            store=store,
            bus=EventBus(store),
            runs_root=tmp_path / "runs",
            chat=chat,
        )
    )
    test_client = TestClient(app)

    response = test_client.post(
        "/runs/run-1/messages", json={"message": "测试通过了吗？"}
    )

    assert response.status_code == 200
    assert response.json()["reply"] == "测试阶段通过了。"
    assert chat.calls[0][:2] == ("run-1", "测试通过了吗？")
    events = store.list_events("run-1")
    assert [event.type for event in events[-2:]] == [
        "user_message",
        "assistant_message",
    ]
    assert events[-1].payload["message"] == "测试阶段通过了。"


def test_chat_without_service_returns_503(client) -> None:
    test_client, store, _ = client
    store.append("run-1", "test_finished", {"accepted": True}, stage="test")

    response = test_client.post("/runs/run-1/messages", json={"message": "hi"})

    assert response.status_code == 503


def test_prompt_snapshot_list_detail_and_diff(tmp_path: Path) -> None:
    store = EventStore(tmp_path / "events.sqlite")
    run_root = tmp_path / "runs" / "run-1"
    for attempt, content in [
        ("dev-a", "line1\nline2\n"),
        ("dev-b", "line1\nline3\n"),
    ]:
        artifact = run_root / "artifacts" / attempt
        artifact.mkdir(parents=True)
        (artifact / "prompt.md").write_text(content, encoding="utf-8")
        store.append(
            "run-1",
            "attempt_finished",
            {
                "stage": "dev",
                "attempt_id": attempt,
                "accepted": True,
                "prompt_ref": f"artifacts/{attempt}/prompt.md",
                "prompt_sha256": "abc",
                "prompt_chars": len(content),
                "prompt_version": "2026-12-07.1",
                "template": "security",
                "model": "Qwen/Qwen3.8-Flash-Next",
                "knowledge_refs": 0,
            },
            stage="dev",
            attempt_id=attempt,
        )
    app = create_app(
        AppContext(store=store, bus=EventBus(store), runs_root=tmp_path / "runs")
    )
    test_client = TestClient(app)

    listed = test_client.get("/runs/run-1/prompts").json()
    detail = test_client.get("/runs/run-1/prompts/dev-b").json()

    assert [item["attempt_id"] for item in listed] == ["dev-a", "dev-b"]
    assert detail["content"] == "line1\nline3\n"
    assert detail["previous_attempt_id"] == "dev-a"
    assert "-line2" in detail["diff"]
    assert "+line3" in detail["diff"]
    assert test_client.get("/runs/run-1/prompts/missing").status_code == 404
    assert test_client.get("/runs/run-1/prompts/bad.id").status_code == 400


def test_prompt_path_traversal_is_rejected(tmp_path: Path) -> None:
    store = EventStore(tmp_path / "events.sqlite")
    secret = tmp_path / "secret.txt"
    secret.write_text("do not expose", encoding="utf-8")
    store.append(
        "run-1",
        "attempt_finished",
        {
            "stage": "dev",
            "attempt_id": "dev-a",
            "prompt_ref": "../../secret.txt",
        },
        stage="dev",
        attempt_id="dev-a",
    )
    app = create_app(
        AppContext(store=store, bus=EventBus(store), runs_root=tmp_path / "runs")
    )

    response = TestClient(app).get("/runs/run-1/prompts/dev-a")

    assert response.status_code == 400


def test_knowledge_list_and_review(tmp_path: Path) -> None:
    store = EventStore(tmp_path / "events.sqlite")
    knowledge = KnowledgeStore(tmp_path / "knowledge.sqlite")
    entry = knowledge.add(
        project_id="DEMO_PROJECT",
        content="修改入库单后必须构建 DemoApp.Web。",
        ticket_key="DEMO-1",
    )
    app = create_app(
        AppContext(
            store=store,
            bus=EventBus(store),
            knowledge_store=knowledge,
        )
    )
    test_client = TestClient(app)

    proposed = test_client.get("/knowledge?status=proposed").json()
    accepted = test_client.post(f"/knowledge/{entry.id}/accept").json()

    assert [item["id"] for item in proposed] == [entry.id]
    assert accepted["status"] == "accepted"
    assert test_client.get("/knowledge?status=proposed").json() == []
    assert test_client.post("/knowledge/999/accept").status_code == 404


def test_start_run_forwards_template_and_stage_overrides(client) -> None:
    test_client, _, controller = client

    response = test_client.post(
        "/runs",
        json={
            "ticket_key": "DEMO-101",
            "template": "security",
            "stage_overrides": {
                "plan": {"agent": "claude-code", "model": "internal-model"}
            },
        },
    )

    assert response.status_code == 200
    assert controller.calls[-1] == (
        "start",
        {
            "ticket_key": "DEMO-101",
            "template": "security",
            "stage_overrides": {
                "plan": {"agent": "claude-code", "model": "internal-model"}
            },
        },
    )


def test_routing_options_are_sanitized(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    store = EventStore(tmp_path / "events.sqlite")
    app = create_app(
        AppContext(
            store=store,
            bus=EventBus(store),
            templates_dir=root / "templates",
        )
    )
    client = TestClient(app)

    response = client.get("/routing/options")

    assert response.status_code == 200
    data = response.json()
    assert {item["name"] for item in data["templates"]} == {"standard", "security"}
    assert data["templates"][0]["stages"]["plan"]["base_url_env"]
    serialized = str(data)
    assert "ANTHROPIC_AUTH_TOKEN=" not in serialized
    assert "https://internal" not in serialized


def test_create_app_uses_templates_dir_env(tmp_path: Path, monkeypatch) -> None:
    templates = tmp_path / "templates"
    templates.mkdir()
    monkeypatch.setenv("TEMPLATES_DIR", str(templates))
    monkeypatch.setenv("PROJECTS_FILE", str(tmp_path / "missing.yaml"))
    monkeypatch.setenv("RUNS_ROOT", str(tmp_path / "runs"))

    app = create_app()

    assert app.state.context.templates_dir == templates.resolve()
