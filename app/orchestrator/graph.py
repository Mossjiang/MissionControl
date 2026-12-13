from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt


class State(TypedDict, total=False):
    run_id: str
    ticket: dict[str, Any]
    run_dir: str
    project_id: str
    jira_project_key: str
    last_accepted_commit: str
    plan_override: str
    dev_override: str
    template_override: str
    stage_overrides: dict[str, Any]
    routing: dict[str, Any]
    plan: dict[str, Any]
    approval: dict[str, Any]
    dev: dict[str, Any]
    test: dict[str, Any]
    jira: dict[str, Any]
    knowledge: list[dict[str, Any]]
    knowledge_proposals: list[dict[str, Any]]
    screenshots: list[dict[str, Any]]
    pending_retry: dict[str, Any]
    retry_decision: dict[str, Any]
    pending_limit: dict[str, Any]
    limit_decision: dict[str, Any]
    stopped: bool
    status: str


Node = Callable[[State], dict[str, Any] | Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class GraphDeps:
    ingest: Node
    route: Node
    plan: Node
    dev: Node
    test: Node
    jira_sync: Node
    retrospect: Node


def _accepted(state: State, key: str) -> bool:
    return bool((state.get(key) or {}).get("accepted"))


def _after_plan(state: State) -> str:
    if state.get("stopped"):
        return "blocked"
    if state.get("pending_limit"):
        return "gate_limit"
    return "gate_plan" if _accepted(state, "plan") else "gate_retry"


def _after_plan_gate(state: State) -> str:
    approval = state.get("approval") or {}
    approved = bool(approval.get("approved")) if isinstance(approval, dict) else bool(approval)
    return "dev" if approved else "blocked"


def _after_dev(state: State) -> str:
    if state.get("stopped"):
        return "blocked"
    if state.get("pending_limit"):
        return "gate_limit"
    return "test" if _accepted(state, "dev") else "gate_retry"


def _after_test(state: State) -> str:
    if state.get("stopped"):
        return "blocked"
    if state.get("pending_limit"):
        return "gate_limit"
    return "jira_sync" if _accepted(state, "test") else "gate_retry"


def _after_limit(state: State) -> str:
    decision = state.get("limit_decision") or {}
    action = decision.get("action") if isinstance(decision, dict) else None
    if action not in ("continue", "restart-summary"):
        return "blocked"
    pending = state.get("pending_limit") or {}
    stage = pending.get("stage")
    return stage if stage in ("plan", "dev", "test") else "blocked"


def _after_retry(state: State) -> str:
    decision = state.get("retry_decision") or {}
    action = decision.get("action") if isinstance(decision, dict) else None
    if action != "retry":
        return "blocked"
    pending = state.get("pending_retry") or {}
    stage = pending.get("stage")
    mode = decision.get("mode") or pending.get("default_mode")
    if stage == "test" and mode == "fix-in-dev":
        return "dev"
    return stage if stage in ("plan", "dev", "test") else "blocked"


def _gate_plan(state: State) -> dict[str, Any]:
    decision = interrupt(
        {
            "gate": "plan",
            "plan": state.get("plan"),
            "question": "Approve this plan?",
        }
    )
    approved = bool(decision.get("approved")) if isinstance(decision, dict) else bool(decision)
    approval = decision if isinstance(decision, dict) else {"approved": approved}
    return {
        "approval": approval,
        "status": "approved" if approved else "rejected",
    }


def _gate_limit(state: State) -> dict[str, Any]:
    pending = state.get("pending_limit") or {}
    decision = interrupt(
        {
            "gate": "limit",
            "stage": pending.get("stage"),
            "reason": pending.get("reason"),
            "attempt_id": pending.get("attempt_id"),
            "limit_kind": pending.get("limit_kind"),
            "turns": pending.get("turns"),
            "tool_calls": pending.get("tool_calls"),
            "cost_usd": pending.get("cost_usd"),
            "cumulative_cost_usd": pending.get("cumulative_cost_usd"),
            "session_id": pending.get("session_id"),
            "resumable": pending.get("resumable"),
            "can_continue": pending.get("can_continue"),
            "can_restart": pending.get("can_restart"),
            "next_limits": pending.get("next_limits") or {},
            "summary_ref": pending.get("summary_ref"),
            "summary_preview": pending.get("summary_preview"),
            "options": ["continue", "restart-summary", "abort"],
        }
    )
    return {"limit_decision": decision}


def _gate_retry(state: State) -> dict[str, Any]:
    pending = state.get("pending_retry") or {}
    decision = interrupt(
        {
            "gate": "retry",
            "stage": pending.get("stage"),
            "reason": pending.get("reason"),
            "attempt_id": pending.get("attempt_id"),
            "diff_summary": pending.get("diff_summary"),
            "failure_summary": pending.get("failure_summary"),
            "failed_checks": pending.get("failed_checks") or [],
            "report_ref": pending.get("report_ref"),
            "retry_modes": pending.get("retry_modes") or ["restart-clean"],
            "default_mode": pending.get("default_mode") or "restart-clean",
            "options": ["retry", "abort"],
        }
    )
    return {"retry_decision": decision}


def _blocked(state: State) -> dict[str, Any]:
    return {"status": "blocked"}


def _finish(state: State) -> dict[str, Any]:
    return {"status": "done"}


def build_graph(deps: GraphDeps, checkpointer):
    graph = StateGraph(State)
    graph.add_node("ingest", deps.ingest)
    graph.add_node("route", deps.route)
    graph.add_node("plan", deps.plan)
    graph.add_node("gate_plan", _gate_plan)
    graph.add_node("dev", deps.dev)
    graph.add_node("test", deps.test)
    graph.add_node("jira_sync", deps.jira_sync)
    graph.add_node("retrospect", deps.retrospect)
    graph.add_node("gate_retry", _gate_retry)
    graph.add_node("gate_limit", _gate_limit)
    graph.add_node("blocked", _blocked)
    graph.add_node("finish", _finish)

    graph.add_edge(START, "ingest")
    graph.add_edge("ingest", "route")
    graph.add_edge("route", "plan")
    graph.add_conditional_edges(
        "plan",
        _after_plan,
        {
            "gate_plan": "gate_plan",
            "gate_retry": "gate_retry",
            "gate_limit": "gate_limit",
            "blocked": "blocked",
        },
    )
    graph.add_conditional_edges(
        "gate_plan",
        _after_plan_gate,
        {"dev": "dev", "blocked": "blocked"},
    )
    graph.add_conditional_edges(
        "dev",
        _after_dev,
        {
            "test": "test",
            "gate_retry": "gate_retry",
            "gate_limit": "gate_limit",
            "blocked": "blocked",
        },
    )
    graph.add_conditional_edges(
        "test",
        _after_test,
        {
            "jira_sync": "jira_sync",
            "gate_retry": "gate_retry",
            "gate_limit": "gate_limit",
            "blocked": "blocked",
        },
    )
    graph.add_edge("jira_sync", "retrospect")
    graph.add_edge("retrospect", "finish")
    graph.add_conditional_edges(
        "gate_retry",
        _after_retry,
        {"plan": "plan", "dev": "dev", "test": "test", "blocked": "blocked"},
    )
    graph.add_conditional_edges(
        "gate_limit",
        _after_limit,
        {"plan": "plan", "dev": "dev", "test": "test", "blocked": "blocked"},
    )
    graph.add_edge("blocked", END)
    graph.add_edge("finish", END)
    return graph.compile(checkpointer=checkpointer)
