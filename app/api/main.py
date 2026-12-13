from __future__ import annotations

import inspect
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI

from app.api.actions import router as actions_router
from app.api.context import AppContext
from app.api.events import router as events_router
from app.api.knowledge import router as knowledge_router
from app.api.messages import router as messages_router
from app.api.prompts import router as prompts_router
from app.api.routing import router as routing_router
from app.api.runs import router as runs_router
from app.events.projection import list_runs
from app.events.store import EventBus, EventStore

ROOT = Path(__file__).resolve().parents[2]


def create_app(context: AppContext | None = None) -> FastAPI:
    if context is None:
        runs_root = Path(os.environ.get("RUNS_ROOT", "runs")).expanduser().resolve()
        store = EventStore(runs_root / "events.sqlite")
        bus = EventBus(store)
        controller = None
        chat = None
        try:
            from app.control.defaults import build_default_controller

            controller = build_default_controller(store, bus)
        except Exception:
            controller = None
        try:
            from app.control.chat import build_default_chat

            chat = build_default_chat()
        except Exception:
            chat = None
        context = AppContext(
            store=store,
            bus=bus,
            controller=controller,
            runs_root=runs_root,
            chat=chat,
            knowledge_store=getattr(controller, "knowledge_store", None),
            templates_dir=Path(
                os.environ.get("TEMPLATES_DIR", str(ROOT / "templates"))
            ).expanduser().resolve(),
        )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        controller = context.controller
        reconcile = getattr(controller, "reconcile_interrupted_runs", None)
        if callable(reconcile):
            active = [
                summary.run_id
                for summary in list_runs(context.store)
                if summary.status in ("starting", "in_progress", "stopping")
            ]
            try:
                reconcile(active)
            except Exception:
                pass
        try:
            yield
        finally:
            close = getattr(controller, "close", None)
            if callable(close):
                try:
                    result = close()
                    if inspect.isawaitable(result):
                        await result
                except Exception:
                    pass

    app = FastAPI(title="Jira Mission Control", lifespan=lifespan)
    app.state.context = context

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(runs_router)
    app.include_router(events_router)
    app.include_router(actions_router)
    app.include_router(messages_router)
    app.include_router(knowledge_router)
    app.include_router(prompts_router)
    app.include_router(routing_router)
    return app
