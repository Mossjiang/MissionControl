from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import jieba

jieba.setLogLevel(logging.WARNING)

SCHEMA = """
CREATE TABLE IF NOT EXISTS knowledge (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    run_id TEXT,
    ticket_key TEXT,
    type TEXT NOT NULL,
    content TEXT NOT NULL,
    status TEXT NOT NULL,
    confidence REAL NOT NULL,
    provenance TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_knowledge_project_status
    ON knowledge (project_id, status);
CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(
    entry_id UNINDEXED,
    content,
    tokens,
    tokenize='unicode61'
);
"""


@dataclass(frozen=True)
class KnowledgeEntry:
    id: int
    project_id: str
    run_id: str | None
    ticket_key: str | None
    type: str
    content: str
    status: str
    confidence: float
    provenance: dict[str, Any]
    created_at: str
    updated_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def segment(text: str) -> list[str]:
    return [token.strip() for token in jieba.cut_for_search(text) if token.strip()]


class KnowledgeStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = self._connect()
        try:
            connection.executescript(SCHEMA)
            connection.commit()
        finally:
            connection.close()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    def add(
        self,
        *,
        project_id: str,
        content: str,
        run_id: str | None = None,
        ticket_key: str | None = None,
        entry_type: str = "lesson",
        confidence: float = 0.6,
        provenance: dict[str, Any] | None = None,
    ) -> KnowledgeEntry:
        now = _now()
        provenance_json = json.dumps(provenance or {}, ensure_ascii=False)
        connection = self._connect()
        try:
            cursor = connection.execute(
                "INSERT INTO knowledge "
                "(project_id, run_id, ticket_key, type, content, status, "
                "confidence, provenance, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 'proposed', ?, ?, ?, ?)",
                (
                    project_id,
                    run_id,
                    ticket_key,
                    entry_type,
                    content,
                    confidence,
                    provenance_json,
                    now,
                    now,
                ),
            )
            entry_id = int(cursor.lastrowid)
            self._index(connection, entry_id, content)
            connection.commit()
        finally:
            connection.close()
        return self.get(entry_id)

    def _index(self, connection: sqlite3.Connection, entry_id: int, content: str) -> None:
        connection.execute(
            "DELETE FROM knowledge_fts WHERE entry_id = ?", (entry_id,)
        )
        connection.execute(
            "INSERT INTO knowledge_fts (entry_id, content, tokens) VALUES (?, ?, ?)",
            (entry_id, content, " ".join(segment(content))),
        )

    def get(self, entry_id: int) -> KnowledgeEntry:
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT * FROM knowledge WHERE id = ?", (entry_id,)
            ).fetchone()
        finally:
            connection.close()
        if row is None:
            raise KeyError(f"knowledge entry not found: {entry_id}")
        return self._row(row)

    def _row(self, row: sqlite3.Row) -> KnowledgeEntry:
        return KnowledgeEntry(
            id=int(row["id"]),
            project_id=row["project_id"],
            run_id=row["run_id"],
            ticket_key=row["ticket_key"],
            type=row["type"],
            content=row["content"],
            status=row["status"],
            confidence=float(row["confidence"]),
            provenance=json.loads(row["provenance"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def accept(self, entry_id: int) -> KnowledgeEntry:
        return self._set_status(entry_id, "accepted")

    def reject(self, entry_id: int) -> KnowledgeEntry:
        return self._set_status(entry_id, "rejected")

    def _set_status(self, entry_id: int, status: str) -> KnowledgeEntry:
        connection = self._connect()
        try:
            connection.execute(
                "UPDATE knowledge SET status = ?, updated_at = ? WHERE id = ?",
                (status, _now(), entry_id),
            )
            connection.commit()
        finally:
            connection.close()
        return self.get(entry_id)

    def update_content(
        self, entry_id: int, content: str, confidence: float | None = None
    ) -> KnowledgeEntry:
        connection = self._connect()
        try:
            if confidence is None:
                connection.execute(
                    "UPDATE knowledge SET content = ?, updated_at = ? WHERE id = ?",
                    (content, _now(), entry_id),
                )
            else:
                connection.execute(
                    "UPDATE knowledge SET content = ?, confidence = ?, updated_at = ? "
                    "WHERE id = ?",
                    (content, confidence, _now(), entry_id),
                )
            self._index(connection, entry_id, content)
            connection.commit()
        finally:
            connection.close()
        return self.get(entry_id)

    def list_entries(
        self, project_id: str | None = None, *, status: str | None = None
    ) -> list[KnowledgeEntry]:
        query = "SELECT * FROM knowledge"
        conditions: list[str] = []
        values: list[Any] = []
        if project_id is not None:
            conditions.append("project_id = ?")
            values.append(project_id)
        if status is not None:
            conditions.append("status = ?")
            values.append(status)
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        query += " ORDER BY id ASC"
        connection = self._connect()
        try:
            rows = connection.execute(query, values).fetchall()
        finally:
            connection.close()
        return [self._row(row) for row in rows]

    def search(
        self,
        project_id: str,
        query: str,
        *,
        limit: int = 5,
        status: str = "accepted",
    ) -> list[KnowledgeEntry]:
        tokens = segment(query)
        if not tokens:
            return []
        fts_query = " OR ".join(
            'tokens:"' + token.replace('"', '""') + '"' for token in tokens
        )
        connection = self._connect()
        try:
            rows = connection.execute(
                "SELECT k.* FROM knowledge_fts f "
                "JOIN knowledge k ON k.id = f.entry_id "
                "WHERE knowledge_fts MATCH ? AND k.project_id = ? AND k.status = ? "
                "ORDER BY bm25(knowledge_fts) LIMIT ?",
                (fts_query, project_id, status, limit),
            ).fetchall()
        finally:
            connection.close()
        return [self._row(row) for row in rows]

    def retrieve_for_plan(
        self, project_id: str, context: str, *, limit: int = 5
    ) -> list[KnowledgeEntry]:
        return self.search(project_id, context, limit=limit)
