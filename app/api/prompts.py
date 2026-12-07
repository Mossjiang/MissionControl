from __future__ import annotations

import difflib
import re
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException

from app.api.context import AppContext
from app.api.runs import get_context
from app.events.models import Event

router = APIRouter()
_ATTEMPT = re.compile(r"^[A-Za-z0-9_-]+$")


def _prompt_events(context: AppContext, run_id: str) -> list[Event]:
    return [
        event
        for event in context.store.list_events(run_id)
        if event.type == "attempt_finished"
        and isinstance(event.payload.get("prompt_ref"), str)
    ]


def _metadata(event: Event) -> dict:
    payload = event.payload
    return {
        "attempt_id": payload.get("attempt_id"),
        "stage": payload.get("stage"),
        "prompt_ref": payload.get("prompt_ref"),
        "prompt_sha256": payload.get("prompt_sha256"),
        "prompt_chars": payload.get("prompt_chars"),
        "prompt_version": payload.get("prompt_version"),
        "template": payload.get("template"),
        "model": payload.get("model"),
        "knowledge_refs": payload.get("knowledge_refs"),
        "seq": event.seq,
    }


def _read_prompt(context: AppContext, run_id: str, prompt_ref: str) -> str:
    run_dir = (context.runs_root or Path("runs")) / run_id
    path = (run_dir / prompt_ref).resolve()
    artifacts = (run_dir / "artifacts").resolve()
    if artifacts not in path.parents:
        raise HTTPException(status_code=400, detail="invalid prompt reference")
    if not path.exists():
        raise HTTPException(status_code=404, detail="prompt snapshot is missing")
    return path.read_text(encoding="utf-8")


@router.get("/runs/{run_id}/prompts")
def list_prompts(run_id: str, context: AppContext = Depends(get_context)):
    if not context.store.list_events(run_id, limit=1):
        raise HTTPException(status_code=404, detail=f"run not found: {run_id}")
    return [_metadata(event) for event in _prompt_events(context, run_id)]


@router.get("/runs/{run_id}/prompts/{attempt_id}")
def get_prompt(
    run_id: str,
    attempt_id: str,
    context: AppContext = Depends(get_context),
):
    if not _ATTEMPT.fullmatch(attempt_id):
        raise HTTPException(status_code=400, detail="invalid attempt id")
    events = _prompt_events(context, run_id)
    current = next(
        (
            event
            for event in events
            if event.payload.get("attempt_id") == attempt_id
        ),
        None,
    )
    if current is None:
        raise HTTPException(
            status_code=404, detail=f"no prompt snapshot for attempt: {attempt_id}"
        )
    content = _read_prompt(context, run_id, current.payload["prompt_ref"])
    previous = next(
        (
            event
            for event in reversed(events)
            if event.seq < current.seq
            and event.payload.get("stage") == current.payload.get("stage")
        ),
        None,
    )
    diff = None
    previous_attempt_id = None
    if previous is not None:
        previous_attempt_id = previous.payload.get("attempt_id")
        previous_content = _read_prompt(
            context, run_id, previous.payload["prompt_ref"]
        )
        diff = "\n".join(
            difflib.unified_diff(
                previous_content.splitlines(),
                content.splitlines(),
                fromfile=str(previous_attempt_id),
                tofile=str(attempt_id),
                lineterm="",
            )
        )[:30000]
    return {
        **_metadata(current),
        "content": content,
        "previous_attempt_id": previous_attempt_id,
        "diff": diff,
    }
