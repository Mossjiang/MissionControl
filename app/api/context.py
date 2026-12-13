from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from app.events.store import EventBus, EventStore
from app.knowledge.store import KnowledgeStore


class InvalidAction(RuntimeError):
    """Raised when an action is not valid for the current run state."""


class ChatService(Protocol):
    async def reply(
        self, run_id: str, message: str, context: dict
    ) -> dict: ...


class RunController(Protocol):
    async def start(
        self,
        ticket_key: str,
        *,
        template: str | None = None,
        stage_overrides: dict | None = None,
    ) -> dict: ...

    async def approve(self, run_id: str, decision: dict | None = None) -> None: ...

    async def reject(self, run_id: str) -> None: ...

    async def retry(
        self, run_id: str, decision: dict | None = None
    ) -> None: ...

    async def limit_continue(
        self, run_id: str, decision: dict | None = None
    ) -> None: ...

    async def limit_restart(
        self, run_id: str, decision: dict | None = None
    ) -> None: ...

    async def abort(self, run_id: str) -> None: ...

    async def stop(self, run_id: str) -> None: ...


@dataclass
class AppContext:
    store: EventStore
    bus: EventBus
    controller: RunController | None = None
    runs_root: Path | None = None
    chat: ChatService | None = None
    knowledge_store: KnowledgeStore | None = None
    templates_dir: Path | None = None
