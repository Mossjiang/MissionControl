from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.api.context import AppContext, InvalidAction
from app.api.runs import get_context
from app.events.models import Event

router = APIRouter()


def _unresolved_gate(events: list[Event]) -> Event | None:
    last_open = None
    last_resolved = None
    for event in events:
        if event.type == "gate_opened":
            last_open = event
        elif event.type == "gate_resolved":
            last_resolved = event
    if last_open is None:
        return None
    if last_resolved is not None and last_resolved.seq > last_open.seq:
        return None
    return last_open


def _decision_message(action: str, decision: dict | None) -> str:
    if action == "approve":
        return "人工已批准计划。"
    if action == "reject":
        return "人工已拒绝计划。"
    if action == "retry":
        mode = (decision or {}).get("mode")
        return f"人工要求重试（{mode}）。" if mode else "人工要求重试。"
    if action == "limit-continue":
        return "人工选择继续当前 agent 会话。"
    if action == "limit-restart":
        return "人工选择总结现有结果后重启。"
    if action == "stop":
        return "人工终止运行中的 run。"
    return "人工已终止 run。"


class RunAction(BaseModel):
    action: Literal[
        "approve",
        "reject",
        "retry",
        "abort",
        "stop",
        "limit-continue",
        "limit-restart",
    ]
    decision: dict | None = None


@router.post("/runs/{run_id}/actions")
async def run_action(
    run_id: str,
    body: RunAction,
    context: AppContext = Depends(get_context),
):
    if not context.store.list_events(run_id, limit=1):
        raise HTTPException(status_code=404, detail=f"run not found: {run_id}")
    if context.controller is None:
        raise HTTPException(status_code=503, detail="run controller is not configured")
    try:
        if body.action == "approve":
            await context.controller.approve(run_id, body.decision)
        elif body.action == "reject":
            await context.controller.reject(run_id)
        elif body.action == "retry":
            await context.controller.retry(run_id, body.decision)
        elif body.action == "limit-continue":
            await context.controller.limit_continue(run_id, body.decision)
        elif body.action == "limit-restart":
            await context.controller.limit_restart(run_id, body.decision)
        elif body.action == "stop":
            await context.controller.stop(run_id)
        else:
            await context.controller.abort(run_id)
    except InvalidAction as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    events = context.store.list_events(run_id)
    gate = _unresolved_gate(events)
    gate_payload = (gate.payload or {}) if gate is not None else {}
    stage = (
        (gate.stage if gate is not None else None)
        or gate_payload.get("stage")
        or (events[-1].stage if events else None)
    )
    context.store.append(
        run_id,
        "review_decision",
        {
            "message": _decision_message(body.action, body.decision),
            "action": body.action,
            "decision": body.decision or {},
            "gate": gate_payload.get("gate"),
            "stage": stage,
            "attempt_id": gate_payload.get("attempt_id"),
            "gate_seq": gate.seq if gate is not None else None,
        },
        stage=stage,
        attempt_id=gate_payload.get("attempt_id"),
    )
    return {"run_id": run_id, "action": body.action, "accepted": True}
