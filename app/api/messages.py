from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.api.context import AppContext
from app.api.runs import get_context
from app.api.projection import summarize_run

router = APIRouter()


class ChatMessage(BaseModel):
    message: str = Field(min_length=1, max_length=4000)


@router.post("/runs/{run_id}/messages")
async def post_message(
    run_id: str,
    body: ChatMessage,
    context: AppContext = Depends(get_context),
):
    if not context.store.list_events(run_id, limit=1):
        raise HTTPException(status_code=404, detail=f"run not found: {run_id}")
    if context.chat is None:
        raise HTTPException(status_code=503, detail="chat service is not configured")
    summary = summarize_run(context.store, run_id)
    events = context.store.list_events(run_id)
    history = [
        {
            "role": "user" if event.type == "user_message" else "assistant",
            "content": str(event.payload.get("message") or ""),
        }
        for event in events
        if event.type in ("user_message", "assistant_message")
    ]
    context.store.append(
        run_id,
        "user_message",
        {"message": body.message},
    )
    result = await context.chat.reply(
        run_id,
        body.message,
        {
            "summary": summary.to_dict() if summary else {},
            "events": [
                {"type": event.type, "payload": event.payload}
                for event in events
                if event.type
                in (
                    "attempt_started",
                    "attempt_finished",
                    "test_finished",
                    "jira_sync",
                    "retrospect",
                    "knowledge_retrieved",
                    "gate_opened",
                    "gate_resolved",
                    "review_request",
                    "review_decision",
                    "session_failed",
                    "action_failed",
                )
            ],
            "history": history,
            "artifacts": {
                "run_dir": str((context.runs_root or "runs") / run_id),
            },
        },
    )
    content = result.get("reply") or f"[chat unavailable] {result.get('error') or ''}".strip()
    context.store.append(
        run_id,
        "assistant_message",
        {
            "message": content,
            "model": result.get("model"),
            "status": result.get("status"),
            "error": result.get("error"),
            "duration_ms": result.get("duration_ms"),
        },
    )
    return {
        "run_id": run_id,
        "reply": content,
        "status": result.get("status"),
        "error": result.get("error"),
    }
