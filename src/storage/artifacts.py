"""
Lightweight history store for *generated artifacts* — Compare runs and
Document Builder drafts. Kept separate from the Client/Matter/Document schema so
it stays simple: one flat table, one JSON payload per row, scoped by user.

Row shape:
    id          "a_xxx"
    user_id     owner
    kind        'compare' | 'builder'
    title       short heading shown in the history list
    subtitle    secondary line (doc names, or document type)
    data        JSON blob (the full result / draft needed to re-open it)
    created_at  ISO-8601
"""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..config import get_settings

_SCHEMA = """
CREATE TABLE IF NOT EXISTS artifacts (
    id          TEXT PRIMARY KEY,
    user_id     TEXT,
    kind        TEXT,
    title       TEXT,
    subtitle    TEXT,
    data        TEXT,
    created_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_artifacts_user
    ON artifacts(user_id, kind, created_at);
"""


def _now() -> str:
    return datetime.utcnow().isoformat(timespec="seconds")


class ArtifactStore:
    def __init__(self, db_path: Optional[Path] = None):
        s = get_settings()
        self.db_path = Path(db_path or s.storage.sqlite_db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._connect() as conn:
            conn.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def add(self, user_id: str, kind: str, title: str, subtitle: str,
            data: Dict[str, Any]) -> str:
        aid = "a_" + uuid.uuid4().hex[:12]
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO artifacts (id, user_id, kind, title, subtitle, data, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (aid, user_id, kind, title[:200], subtitle[:300],
                 json.dumps(data, ensure_ascii=False), _now()),
            )
        return aid

    def list(self, user_id: str, kind: Optional[str] = None,
             limit: int = 50) -> List[Dict[str, Any]]:
        """List rows WITHOUT the heavy data blob (for the history sidebar)."""
        sql = ("SELECT id, kind, title, subtitle, created_at FROM artifacts "
               "WHERE user_id = ?")
        params: List[Any] = [user_id]
        if kind:
            sql += " AND kind = ?"
            params.append(kind)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def get(self, aid: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM artifacts WHERE id = ?", (aid,)).fetchone()
        if not row:
            return None
        d = dict(row)
        try:
            d["data"] = json.loads(d.get("data") or "{}")
        except (json.JSONDecodeError, TypeError):
            d["data"] = {}
        return d

    def owner_of(self, aid: str) -> Optional[str]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT user_id FROM artifacts WHERE id = ?", (aid,)).fetchone()
        return row["user_id"] if row else None

    def update(self, aid: str, user_id: str, title: Optional[str] = None,
               subtitle: Optional[str] = None,
               data: Optional[Dict[str, Any]] = None) -> bool:
        sets: List[str] = []
        params: List[Any] = []
        if title is not None:
            sets.append("title = ?"); params.append(title[:200])
        if subtitle is not None:
            sets.append("subtitle = ?"); params.append(subtitle[:300])
        if data is not None:
            sets.append("data = ?"); params.append(json.dumps(data, ensure_ascii=False))
        if not sets:
            return False
        params += [aid, user_id]
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE artifacts SET " + ", ".join(sets) + " WHERE id = ? AND user_id = ?",
                params)
            return cur.rowcount > 0

    def delete(self, aid: str, user_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM artifacts WHERE id = ? AND user_id = ?", (aid, user_id))
            return cur.rowcount > 0


_singleton: Optional[ArtifactStore] = None


def get_artifacts() -> ArtifactStore:
    global _singleton
    if _singleton is None:
        _singleton = ArtifactStore()
    return _singleton
