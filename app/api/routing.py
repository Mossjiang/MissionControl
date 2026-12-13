from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from app.api.context import AppContext
from app.api.runs import get_context
from app.routing.resolver import STAGES, load_templates

router = APIRouter()


def _stage_view(entry: dict) -> dict:
    return {
        key: entry.get(key)
        for key in (
            "agent",
            "provider",
            "model",
            "internal",
            "profile",
            "base_url_env",
            "auth_token_env",
        )
    }


@router.get("/routing/options")
def routing_options(context: AppContext = Depends(get_context)):
    """Return sanitized template/stage choices for the session form.

    Only environment variable names are returned; endpoint values and tokens
    never leave the backend.
    """
    if context.templates_dir is None:
        raise HTTPException(status_code=503, detail="templates are not configured")
    try:
        templates = load_templates(context.templates_dir)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {
        "agents": ["claude-code", "dsh"],
        "templates": [
            {
                "name": template["name"],
                "sensitivity": template.get("sensitivity"),
                "internal_only": bool(template.get("internal_only")),
                "orchestrator": _stage_view(template.get("orchestrator") or {}),
                "stages": {
                    stage: _stage_view(template["stages"][stage])
                    for stage in STAGES
                },
            }
            for template in templates.values()
        ],
    }
