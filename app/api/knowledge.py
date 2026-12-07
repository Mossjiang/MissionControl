from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from app.api.context import AppContext
from app.api.runs import get_context

router = APIRouter()


@router.get("/knowledge")
def list_knowledge(
    project_id: str | None = None,
    status: str | None = None,
    context: AppContext = Depends(get_context),
):
    if context.knowledge_store is None:
        return []
    return [
        entry.to_dict()
        for entry in context.knowledge_store.list_entries(
            project_id, status=status
        )
    ]


@router.post("/knowledge/{entry_id}/accept")
def accept_knowledge(
    entry_id: int, context: AppContext = Depends(get_context)
):
    if context.knowledge_store is None:
        raise HTTPException(status_code=503, detail="knowledge store is not configured")
    try:
        return context.knowledge_store.accept(entry_id).to_dict()
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/knowledge/{entry_id}/reject")
def reject_knowledge(
    entry_id: int, context: AppContext = Depends(get_context)
):
    if context.knowledge_store is None:
        raise HTTPException(status_code=503, detail="knowledge store is not configured")
    try:
        return context.knowledge_store.reject(entry_id).to_dict()
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
