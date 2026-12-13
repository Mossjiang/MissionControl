from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator

from app.events.models import Event

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    type TEXT NOT NULL,
    stage TEXT,
    attempt_id TEXT,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (run_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_events_run_seq ON events (run_id, seq);
"""


class EventStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.Lock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    def _initialize(self) -> None:
        connection = self._connect()
        try:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA synchronous = NORMAL")
            connection.executescript(SCHEMA)
            connection.commit()
        finally:
            connection.close()

    def append(
        self,
        run_id: str,
        event_type: str,
        payload: dict[str, Any] | None = None,
        *,
        stage: str | None = None,
        attempt_id: str | None = None,
    ) -> Event:
        created_at = datetime.now(timezone.utc).isoformat()
        payload_json = json.dumps(payload or {}, ensure_ascii=False)
        with self._write_lock:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    "SELECT COALESCE(MAX(seq), 0) + 1 FROM events WHERE run_id = ?",
                    (run_id,),
                ).fetchone()
                seq = int(row[0])
                cursor = connection.execute(
                    "INSERT INTO events "
                    "(run_id, seq, type, stage, attempt_id, payload, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        run_id,
                        seq,
                        event_type,
                        stage,
                        attempt_id,
                        payload_json,
                        created_at,
                    ),
                )
                event_id = int(cursor.lastrowid)
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()
        return Event(
            id=event_id,
            run_id=run_id,
            seq=seq,
            type=event_type,
            stage=stage,
            attempt_id=attempt_id,
            payload=payload or {},
            created_at=created_at,
        )

    def list_run_ids(self) -> list[str]:
        connection = self._connect()
        try:
            rows = connection.execute(
                "SELECT run_id FROM events GROUP BY run_id ORDER BY MAX(id) DESC"
            ).fetchall()
        finally:
            connection.close()
        return [row[0] for row in rows]

    def list_events(
        self,
        run_id: str,
        *,
        after_seq: int = 0,
        limit: int = 1000,
    ) -> list[Event]:
        connection = self._connect()
        try:
            rows = connection.execute(
                "SELECT id, run_id, seq, type, stage, attempt_id, payload, created_at "
                "FROM events WHERE run_id = ? AND seq > ? "
                "ORDER BY seq ASC LIMIT ?",
                (run_id, after_seq, limit),
            ).fetchall()
        finally:
            connection.close()
        events: list[Event] = []
        for row in rows:
            try:
                payload = json.loads(row[6])
            except json.JSONDecodeError:
                payload = {}
            events.append(
                Event(
                    id=int(row[0]),
                    run_id=row[1],
                    seq=int(row[2]),
                    type=row[3],
                    stage=row[4],
                    attempt_id=row[5],
                    payload=payload,
                    created_at=row[7],
                )
            )
        return events


class EventBus:
    def __init__(self, store: EventStore) -> None:
        self.store = store
        self._conditions: dict[str, asyncio.Condition] = {}

    def _condition(self, run_id: str) -> asyncio.Condition:
        condition = self._conditions.get(run_id)
        if condition is None:
            condition = asyncio.Condition()
            self._conditions[run_id] = condition
        return condition

    async def append(
        self,
        run_id: str,
        event_type: str,
        payload: dict[str, Any] | None = None,
        *,
        stage: str | None = None,
        attempt_id: str | None = None,
    ) -> Event:
        condition = self._condition(run_id)
        async with condition:
            event = self.store.append(
                run_id,
                event_type,
                payload,
                stage=stage,
                attempt_id=attempt_id,
            )
            condition.notify_all()
            return event

    async def stream(
        self, run_id: str, *, after_seq: int = 0
    ) -> AsyncIterator[Event]:
        condition = self._condition(run_id)
        last_seq = after_seq
        while True:
            for event in self.store.list_events(run_id, after_seq=last_seq):
                last_seq = event.seq
                yield event
            async with condition:
                if self.store.list_events(run_id, after_seq=last_seq):
                    continue
                try:
                    # Runtime/controller writes go straight to EventStore, so
                    # wake periodically as well as on explicit bus appends.
                    await asyncio.wait_for(condition.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    pass


def format_sse(event: Event) -> str:
    data = json.dumps(event.to_dict(), ensure_ascii=False)
    return f"id: {event.seq}\nevent: {event.type}\ndata: {data}\n\n"
