"""
Lightweight SQLite store for the Catalyst Legal AI MVP.

Three tables — kept intentionally minimal:

    clients
      - client_id     TEXT PK
      - name          TEXT
      - kind          TEXT  nullable  ('individual' | 'company')
      - created_at    TEXT  (ISO)

    matters
      - matter_id     TEXT PK
      - client_id     TEXT FK -> clients(client_id)
      - name          TEXT
      - matter_type   TEXT  nullable  ('contract' | 'property' | 'other')
      - status        TEXT  'open' | 'closed'
      - created_at    TEXT  (ISO)

    documents
      - doc_id              TEXT PK
      - matter_id           TEXT  FK -> matters(matter_id)   (NEW in v2)
      - original_filename   TEXT
      - file_ext            TEXT
      - file_size_bytes     INTEGER
      - total_pages         INTEGER
      - total_chars         INTEGER
      - used_ocr            INTEGER (0/1)
      - status              TEXT  (ingesting | analyzing | ready | error)
      - error               TEXT  nullable
      - analysis_json_path  TEXT  nullable
      - document_type       TEXT  nullable
      - risk_level          TEXT  nullable
      - uploaded_at         TEXT  (ISO)
      - analyzed_at         TEXT  (ISO) nullable

On first launch the store ensures an "Unassigned" Client with an "Inbox"
Matter exists, and any pre-v2 documents (those whose matter_id IS NULL) are
backfilled into that Inbox so nothing breaks.
"""
from __future__ import annotations

import logging
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..config import get_settings

logger = logging.getLogger(__name__)


# Special sentinel IDs for the "everything else" lane. These are stable so
# the migration is idempotent and the API can reference them directly.
# Legacy globals (pre-multi-user). Per-user workspaces now derive their own
# sentinel ids via inbox_id()/unassigned_id() below.
UNASSIGNED_CLIENT_ID = "unassigned"
INBOX_MATTER_ID = "inbox"


def unassigned_id(user_id: str) -> str:
    return f"unassigned__{user_id}"


def inbox_id(user_id: str) -> str:
    return f"inbox__{user_id}"


def is_sentinel_client(client_id: str) -> bool:
    return client_id == UNASSIGNED_CLIENT_ID or client_id.startswith("unassigned__")


def is_sentinel_matter(matter_id: str) -> bool:
    return matter_id == INBOX_MATTER_ID or matter_id.startswith("inbox__")


# NOTE: the documents.matter_id column is added by _migrate() below, AFTER
# this schema runs, so any pre-v2 database (with the old documents table but
# no matter_id column) upgrades cleanly. Index on matter_id is created at the
# end of _migrate().
_SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    client_id   TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    kind        TEXT,
    user_id     TEXT,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS matters (
    matter_id    TEXT PRIMARY KEY,
    client_id    TEXT NOT NULL REFERENCES clients(client_id) ON DELETE CASCADE,
    name         TEXT NOT NULL,
    matter_type  TEXT,
    status       TEXT NOT NULL DEFAULT 'open',
    created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_matters_client_id ON matters(client_id);

CREATE TABLE IF NOT EXISTS documents (
    doc_id              TEXT PRIMARY KEY,
    original_filename   TEXT NOT NULL,
    file_ext            TEXT NOT NULL,
    file_size_bytes     INTEGER NOT NULL DEFAULT 0,
    total_pages         INTEGER NOT NULL DEFAULT 0,
    total_chars         INTEGER NOT NULL DEFAULT 0,
    used_ocr            INTEGER NOT NULL DEFAULT 0,
    status              TEXT NOT NULL,
    error               TEXT,
    analysis_json_path  TEXT,
    document_type       TEXT,
    risk_level          TEXT,
    uploaded_at         TEXT NOT NULL,
    analyzed_at         TEXT,
    language            TEXT
);
CREATE INDEX IF NOT EXISTS idx_documents_uploaded_at ON documents(uploaded_at DESC);
"""


def _now() -> str:
    return datetime.utcnow().isoformat(timespec="seconds")


def _new_id(prefix: str = "") -> str:
    return (prefix + uuid.uuid4().hex)[:32] if prefix else uuid.uuid4().hex[:16]


class HistoryStore:
    def __init__(self, db_path: Optional[Path] = None):
        s = get_settings()
        self.db_path = Path(db_path or s.storage.sqlite_db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as conn:
            conn.executescript(_SCHEMA)
            self._migrate(conn)
            self._backfill_orphans(conn)

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------ migration

    def _migrate(self, conn: sqlite3.Connection) -> None:
        """
        Add the matter_id column to the documents table if it doesn't already
        exist, then ensure the index on it. Runs idempotently every startup.
        SQLite can't add a column with a REFERENCES constraint via ALTER, so
        the FK relationship is enforced at the application layer.
        """
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(documents)")}
        if "matter_id" not in cols:
            logger.info("Migrating documents table: adding matter_id column")
            conn.execute("ALTER TABLE documents ADD COLUMN matter_id TEXT")
        if "language" not in cols:
            logger.info("Migrating documents table: adding language column")
            conn.execute("ALTER TABLE documents ADD COLUMN language TEXT")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_documents_matter_id "
            "ON documents(matter_id)"
        )
        # Multi-user: clients gain an owner.
        ccols = {r["name"] for r in conn.execute("PRAGMA table_info(clients)")}
        if "user_id" not in ccols:
            logger.info("Migrating clients table: adding user_id column")
            conn.execute("ALTER TABLE clients ADD COLUMN user_id TEXT")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_clients_user_id ON clients(user_id)"
        )

    def ensure_workspace(self, user_id: str) -> Dict[str, str]:
        """Idempotently create a per-user 'Unassigned' client + 'Inbox' matter.

        Returns the sentinel ids so callers (e.g. quick upload) can target the
        user's inbox without a client first.
        """
        uc_id = unassigned_id(user_id)
        ib_id = inbox_id(user_id)
        with self._conn() as conn:
            if not conn.execute(
                "SELECT 1 FROM clients WHERE client_id = ?", (uc_id,)
            ).fetchone():
                conn.execute(
                    "INSERT INTO clients (client_id, name, kind, user_id, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (uc_id, "Unassigned", None, user_id, _now()),
                )
            if not conn.execute(
                "SELECT 1 FROM matters WHERE matter_id = ?", (ib_id,)
            ).fetchone():
                conn.execute(
                    "INSERT INTO matters "
                    "(matter_id, client_id, name, matter_type, status, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (ib_id, uc_id, "Inbox", "other", "open", _now()),
                )
        return {"unassigned_client_id": uc_id, "inbox_matter_id": ib_id}

    # ----------------------------------------------------- ownership helpers

    def owner_of_client(self, client_id: str) -> Optional[str]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT user_id FROM clients WHERE client_id = ?", (client_id,)
            ).fetchone()
            return row["user_id"] if row else None

    def owner_of_matter(self, matter_id: str) -> Optional[str]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT c.user_id AS uid FROM matters m "
                "JOIN clients c ON c.client_id = m.client_id "
                "WHERE m.matter_id = ?",
                (matter_id,),
            ).fetchone()
            return row["uid"] if row else None

    def owner_of_doc(self, doc_id: str) -> Optional[str]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT c.user_id AS uid FROM documents d "
                "JOIN matters m ON m.matter_id = d.matter_id "
                "JOIN clients c ON c.client_id = m.client_id "
                "WHERE d.doc_id = ?",
                (doc_id,),
            ).fetchone()
            return row["uid"] if row else None

    def _backfill_orphans(self, conn: sqlite3.Connection) -> None:
        """Any documents without a matter_id (pre-v2 rows) → Inbox."""
        n = conn.execute(
            "UPDATE documents SET matter_id = ? WHERE matter_id IS NULL",
            (INBOX_MATTER_ID,),
        ).rowcount
        if n:
            logger.info("Migrated %d orphan documents into Inbox", n)

    # =================================================== CLIENTS ============

    def add_client(
        self, name: str, kind: Optional[str] = None, user_id: Optional[str] = None
    ) -> str:
        client_id = _new_id("c_")
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO clients (client_id, name, kind, user_id, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (client_id, name, kind, user_id, _now()),
            )
        return client_id

    def get_client(self, client_id: str) -> Optional[Dict[str, Any]]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM clients WHERE client_id = ?", (client_id,)
            ).fetchone()
            return dict(row) if row else None

    def list_clients(
        self, q: str = "", user_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """List clients with derived counts (matter_count, document_count).

        When user_id is given, only that user's clients are returned.
        """
        with self._conn() as conn:
            sql = """
                SELECT c.*,
                       COUNT(DISTINCT m.matter_id) AS matter_count,
                       COUNT(DISTINCT d.doc_id)    AS document_count
                FROM clients c
                LEFT JOIN matters m ON m.client_id = c.client_id
                LEFT JOIN documents d ON d.matter_id = m.matter_id
                WHERE 1=1
            """
            params: list = []
            if user_id is not None:
                sql += " AND c.user_id = ?"
                params.append(user_id)
            if q:
                sql += " AND c.name LIKE ?"
                params.append(f"%{q}%")
            sql += """
                GROUP BY c.client_id
                ORDER BY (c.client_id LIKE 'unassigned%') ASC,   -- Unassigned last
                         c.created_at DESC
            """
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def update_client(
        self, client_id: str, name: Optional[str] = None, kind: Optional[str] = None
    ) -> None:
        # The Unassigned/Inbox sentinel may be RENAMED (display name only) — its
        # behaviour keys off the client_id, not the name — but its kind is fixed.
        if is_sentinel_client(client_id):
            kind = None
        sets, params = [], []
        if name is not None:
            sets.append("name = ?")
            params.append(name)
        if kind is not None:
            sets.append("kind = ?")
            params.append(kind)
        if not sets:
            return
        params.append(client_id)
        with self._conn() as conn:
            conn.execute(
                f"UPDATE clients SET {', '.join(sets)} WHERE client_id = ?", params
            )

    def delete_client(self, client_id: str) -> None:
        if is_sentinel_client(client_id):
            raise ValueError("Cannot delete the Unassigned sentinel client")
        with self._conn() as conn:
            conn.execute("DELETE FROM clients WHERE client_id = ?", (client_id,))

    # =================================================== MATTERS ============

    def add_matter(
        self,
        client_id: str,
        name: str,
        matter_type: Optional[str] = None,
        status: str = "open",
    ) -> str:
        matter_id = _new_id("m_")
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO matters "
                "(matter_id, client_id, name, matter_type, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (matter_id, client_id, name, matter_type, status, _now()),
            )
        return matter_id

    def get_matter(self, matter_id: str) -> Optional[Dict[str, Any]]:
        with self._conn() as conn:
            row = conn.execute(
                """
                SELECT m.*, c.name AS client_name
                FROM matters m
                JOIN clients c ON c.client_id = m.client_id
                WHERE m.matter_id = ?
                """,
                (matter_id,),
            ).fetchone()
            return dict(row) if row else None

    def list_matters(
        self, client_id: Optional[str] = None, q: str = "",
        user_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            sql = """
                SELECT m.*,
                       c.name AS client_name,
                       COUNT(d.doc_id) AS document_count,
                       SUM(CASE WHEN d.risk_level = 'High' THEN 1 ELSE 0 END) AS high_risk_count
                FROM matters m
                JOIN clients c ON c.client_id = m.client_id
                LEFT JOIN documents d ON d.matter_id = m.matter_id
                WHERE 1=1
            """
            params: list = []
            if user_id is not None:
                sql += " AND c.user_id = ?"
                params.append(user_id)
            if client_id:
                sql += " AND m.client_id = ?"
                params.append(client_id)
            if q:
                sql += " AND m.name LIKE ?"
                params.append(f"%{q}%")
            sql += """
                GROUP BY m.matter_id
                ORDER BY (m.matter_id LIKE 'inbox%') ASC,   -- Inbox last within its client
                         m.created_at DESC
            """
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def update_matter(
        self,
        matter_id: str,
        name: Optional[str] = None,
        matter_type: Optional[str] = None,
        status: Optional[str] = None,
    ) -> None:
        if is_sentinel_matter(matter_id):
            raise ValueError("Cannot edit the Inbox sentinel matter")
        sets, params = [], []
        if name is not None:
            sets.append("name = ?")
            params.append(name)
        if matter_type is not None:
            sets.append("matter_type = ?")
            params.append(matter_type)
        if status is not None:
            sets.append("status = ?")
            params.append(status)
        if not sets:
            return
        params.append(matter_id)
        with self._conn() as conn:
            conn.execute(
                f"UPDATE matters SET {', '.join(sets)} WHERE matter_id = ?", params
            )

    def delete_matter(self, matter_id: str) -> None:
        if is_sentinel_matter(matter_id):
            raise ValueError("Cannot delete the Inbox sentinel matter")
        with self._conn() as conn:
            # Move documents in this matter back to the owner's Inbox so they're
            # not orphaned. Derive the owner's inbox from the matter's client.
            owner = conn.execute(
                "SELECT c.user_id AS uid FROM matters m "
                "JOIN clients c ON c.client_id = m.client_id "
                "WHERE m.matter_id = ?",
                (matter_id,),
            ).fetchone()
            target_inbox = inbox_id(owner["uid"]) if owner and owner["uid"] else INBOX_MATTER_ID
            conn.execute(
                "UPDATE documents SET matter_id = ? WHERE matter_id = ?",
                (target_inbox, matter_id),
            )
            conn.execute("DELETE FROM matters WHERE matter_id = ?", (matter_id,))

    def move_document(self, doc_id: str, matter_id: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE documents SET matter_id = ? WHERE doc_id = ?",
                (matter_id, doc_id),
            )

    # ================================================== DOCUMENTS ===========

    def add_document(
        self,
        doc_id: str,
        original_filename: str,
        file_ext: str,
        file_size_bytes: int = 0,
        status: str = "ingesting",
        matter_id: str = INBOX_MATTER_ID,
    ) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO documents
                  (doc_id, matter_id, original_filename, file_ext,
                   file_size_bytes, status, uploaded_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    doc_id,
                    matter_id,
                    original_filename,
                    file_ext,
                    file_size_bytes,
                    status,
                    _now(),
                ),
            )

    def update_ingestion(
        self,
        doc_id: str,
        total_pages: int,
        total_chars: int,
        used_ocr: bool,
        language: Optional[str] = None,
    ) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                UPDATE documents
                SET total_pages = ?, total_chars = ?, used_ocr = ?,
                    language = COALESCE(?, language), status = ?
                WHERE doc_id = ?
                """,
                (
                    total_pages, total_chars, 1 if used_ocr else 0,
                    language, "analyzing", doc_id,
                ),
            )

    def update_analysis(
        self,
        doc_id: str,
        analysis_json_path: str,
        document_type: Optional[str],
        risk_level: Optional[str],
    ) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                UPDATE documents
                SET analysis_json_path = ?, document_type = ?, risk_level = ?,
                    status = ?, analyzed_at = ?
                WHERE doc_id = ?
                """,
                (
                    analysis_json_path,
                    document_type,
                    risk_level,
                    "ready",
                    _now(),
                    doc_id,
                ),
            )

    def mark_error(self, doc_id: str, error: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE documents SET status = ?, error = ? WHERE doc_id = ?",
                ("error", error[:500], doc_id),
            )

    def delete(self, doc_id: str) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM documents WHERE doc_id = ?", (doc_id,))

    def get(self, doc_id: str) -> Optional[Dict[str, Any]]:
        with self._conn() as conn:
            row = conn.execute(
                """
                SELECT d.*,
                       m.name        AS matter_name,
                       m.matter_type AS matter_type,
                       m.client_id   AS client_id,
                       c.name        AS client_name
                FROM documents d
                LEFT JOIN matters m ON m.matter_id = d.matter_id
                LEFT JOIN clients c ON c.client_id = m.client_id
                WHERE d.doc_id = ?
                """,
                (doc_id,),
            ).fetchone()
            return dict(row) if row else None

    def list_recent(
        self,
        limit: int = 100,
        q: str = "",
        matter_id: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            sql = """
                SELECT d.*,
                       m.name      AS matter_name,
                       c.client_id AS client_id,
                       c.name      AS client_name
                FROM documents d
                LEFT JOIN matters m ON m.matter_id = d.matter_id
                LEFT JOIN clients c ON c.client_id = m.client_id
                WHERE 1=1
            """
            params: list = []
            if user_id is not None:
                sql += " AND c.user_id = ?"
                params.append(user_id)
            if matter_id:
                sql += " AND d.matter_id = ?"
                params.append(matter_id)
            if q:
                sql += " AND (d.original_filename LIKE ? OR d.document_type LIKE ?)"
                params.extend([f"%{q}%", f"%{q}%"])
            sql += " ORDER BY d.uploaded_at DESC LIMIT ?"
            params.append(limit)
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def counts(
        self, matter_id: Optional[str] = None, user_id: Optional[str] = None
    ) -> Dict[str, int]:
        with self._conn() as conn:
            sql = """
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN d.status = 'ready' THEN 1 ELSE 0 END) AS ready,
                    SUM(CASE WHEN d.status IN ('ingesting','analyzing') THEN 1 ELSE 0 END) AS pending,
                    SUM(CASE WHEN d.status = 'error' THEN 1 ELSE 0 END) AS errors,
                    SUM(CASE WHEN d.risk_level = 'High' THEN 1 ELSE 0 END) AS high_risk
                FROM documents d
                LEFT JOIN matters m ON m.matter_id = d.matter_id
                LEFT JOIN clients c ON c.client_id = m.client_id
                WHERE 1=1
            """
            params: list = []
            if user_id is not None:
                sql += " AND c.user_id = ?"
                params.append(user_id)
            if matter_id:
                sql += " AND d.matter_id = ?"
                params.append(matter_id)
            row = conn.execute(sql, params).fetchone()
            return {
                "total":     int(row["total"] or 0),
                "ready":     int(row["ready"] or 0),
                "pending":   int(row["pending"] or 0),
                "errors":    int(row["errors"] or 0),
                "high_risk": int(row["high_risk"] or 0),
            }


_singleton: Optional[HistoryStore] = None


def get_history() -> HistoryStore:
    global _singleton
    if _singleton is None:
        _singleton = HistoryStore()
    return _singleton
