from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app.api.context import AppContext, InvalidAction
from app.api.projection import list_runs, summarize_run
from app.evaluation.scorecard import compute_scorecard

router = APIRouter()


class StartRunRequest(BaseModel):
    ticket_key: str


def get_context(request: Request) -> AppContext:
    return request.app.state.context


@router.post("/runs")
async def start_run(
    body: StartRunRequest, context: AppContext = Depends(get_context)
):
    if context.controller is None:
        raise HTTPException(status_code=503, detail="run controller is not configured")
    try:
        return await context.controller.start(body.ticket_key)
    except InvalidAction as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/runs")
def get_runs(context: AppContext = Depends(get_context)):
    return [summary.to_dict() for summary in list_runs(context.store)]


@router.get("/runs/{run_id}")
def get_run(run_id: str, context: AppContext = Depends(get_context)):
    summary = summarize_run(context.store, run_id)
    if summary is None:
        raise HTTPException(status_code=404, detail=f"run not found: {run_id}")
    return summary.to_dict()


@router.get("/runs/{run_id}/scorecard")
def get_scorecard(run_id: str, context: AppContext = Depends(get_context)):
    runs_root = context.runs_root or Path("runs")
    path = runs_root / run_id / "spans.jsonl"
    if not path.exists():
        return {"available": False, "run_id": run_id}
    return {"available": True, **compute_scorecard(path)}
