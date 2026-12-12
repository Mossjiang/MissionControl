from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.api.context import AppContext, InvalidAction
from app.api.runs import get_context

router = APIRouter()


class RunAction(BaseModel):
    action: Literal["approve", "reject", "retry", "abort"]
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
        else:
            await context.controller.abort(run_id)
    except InvalidAction as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"run_id": run_id, "action": body.action, "accepted": True}
