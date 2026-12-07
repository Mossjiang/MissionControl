from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from app.api.context import AppContext
from app.api.runs import get_context
from app.events.store import format_sse

router = APIRouter()


@router.get("/runs/{run_id}/events")
async def stream_run_events(
    run_id: str,
    request: Request,
    after_seq: int = 0,
    context: AppContext = Depends(get_context),
):
    if not context.store.list_events(run_id, limit=1):
        raise HTTPException(status_code=404, detail=f"run not found: {run_id}")
    header = request.headers.get("last-event-id")
    last_seq = after_seq
    if header and header.isdigit():
        last_seq = max(last_seq, int(header))

    async def generate():
        async for event in context.bus.stream(run_id, after_seq=last_seq):
            yield format_sse(event)

    return StreamingResponse(generate(), media_type="text/event-stream")
