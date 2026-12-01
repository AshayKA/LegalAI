"""
Smart Document Vault — searchable store of digitised records.

One row per document. The ORIGINAL file is kept byte-for-byte (so it can always
be downloaded back), alongside AI-extracted filing metadata and the extracted
text, which is mirrored into an FTS5 index for full-text search.

Two things here are deliberately local-only, because they must never cost an AI
call (see the Level 1 / Level 2 split in the brief):
  * `sha256` — exact "already indexed" detection.
  * `fingerprint`/`similarity` — a 64-bit simhash over word shingles, which
    spots "this may be a new version of an existing document" without AI.

`group_id` links versions of the same record; `folder` is a full path such as
"ABC Pvt Ltd/Property Documents/Agreements".
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from ..config import get_settings

_SCHEMA = """
CREATE TABLE IF NOT EXISTS vault_docs (
    id            TEXT PRIMARY KEY,
    user_id       TEXT,
    group_id      TEXT,      -- versions of the same record share this
    version       INTEGER,
    title         TEXT,      -- AI generated, e.g. "Rental Agreement - Rajesh - 15 Mar 2026"
    doc_type      TEXT,      -- Rental Agreement / Sale Deed / Invoice / Aadhaar ...
    folder        TEXT,      -- full path: "ABC Pvt Ltd/Property Documents/Agreements"
    parties       TEXT,      -- JSON list
    doc_number    TEXT,
    issue_date    TEXT,
    expiry_date   TEXT,
    keywords      TEXT,      -- JSON list
    tags          TEXT,      -- JSON list
    language      TEXT,
    pages         INTEGER,
    file_path     TEXT,      -- viewable PDF (photos only); may be ''
    sha256        TEXT,
    body          TEXT,      -- extracted text, for search + download
    created_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_vault_user ON vault_docs(user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_vault_hash ON vault_docs(user_id, sha256);
CREATE INDEX IF NOT EXISTS idx_vault_expiry ON vault_docs(user_id, expiry_date);

CREATE TABLE IF NOT EXISTS vault_folders (
    id         TEXT PRIMARY KEY,
    user_id    TEXT,
    path       TEXT,          -- "ABC Pvt Ltd/Property Documents"
    source     TEXT,          -- default | ai | user
    created_at TEXT,
    UNIQUE(user_id, path)
);
CREATE INDEX IF NOT EXISTS idx_vfolder_user ON vault_folders(user_id, path);

CREATE TABLE IF NOT EXISTS vault_audit (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    TEXT,
    doc_id     TEXT,
    action     TEXT,          -- upload | view | download | edit | rename | delete | share | version | ai
    detail     TEXT,
    ip         TEXT,
    created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_vaudit_user ON vault_audit(user_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_vaudit_doc ON vault_audit(doc_id, id DESC);
"""

# Columns added after the first release. SQLite has no "ADD COLUMN IF NOT
# EXISTS", so they are applied by diffing PRAGMA table_info on every start.
_ADDED_COLUMNS: List[Tuple[str, str, str]] = [
    ("vault_docs", "orig_path",       "TEXT DEFAULT ''"),
    ("vault_docs", "orig_name",       "TEXT DEFAULT ''"),
    ("vault_docs", "mime",            "TEXT DEFAULT ''"),
    ("vault_docs", "size_bytes",      "INTEGER DEFAULT 0"),
    ("vault_docs", "ext",             "TEXT DEFAULT ''"),
    ("vault_docs", "text_source",     "TEXT DEFAULT ''"),   # text | ocr | mixed | none
    ("vault_docs", "ocr_pages",       "INTEGER DEFAULT 0"),
    ("vault_docs", "status",          "TEXT DEFAULT 'indexed'"),  # review|indexed|error
    ("vault_docs", "error",           "TEXT DEFAULT ''"),
    ("vault_docs", "archived",        "INTEGER DEFAULT 0"),
    ("vault_docs", "simhash",         "TEXT DEFAULT ''"),
    ("vault_docs", "uploaded_by",     "TEXT DEFAULT ''"),
    ("vault_docs", "tokens_used",     "INTEGER DEFAULT 0"),
    ("vault_docs", "change_note",     "TEXT DEFAULT ''"),
    # Extended metadata (brief §10)
    ("vault_docs", "client",          "TEXT DEFAULT ''"),
    ("vault_docs", "case_number",     "TEXT DEFAULT ''"),
    ("vault_docs", "property_number", "TEXT DEFAULT ''"),
    ("vault_docs", "amount",          "TEXT DEFAULT ''"),
    ("vault_docs", "address",         "TEXT DEFAULT ''"),
    ("vault_docs", "court",           "TEXT DEFAULT ''"),
    ("vault_docs", "issuer",          "TEXT DEFAULT ''"),
]

# Built-in top-level folders every vault starts with.
FOLDERS = ["Clients", "Property Documents", "Agreements", "Court Cases",
           "Financial Documents", "HR Documents", "Government Records",
           "Personal Records", "Other"]

# Metadata fields the user is allowed to correct by hand.
EDITABLE = {"title", "folder", "doc_type", "tags", "expiry_date", "issue_date",
            "doc_number", "client", "case_number", "property_number", "amount",
            "address", "court", "issuer", "parties", "language", "change_note"}

_JSON_FIELDS = ("parties", "keywords", "tags")


def _now() -> str:
    return datetime.utcnow().isoformat(timespec="seconds")


# ------------------------------------------------------------------- folders

def clean_path(path: str) -> str:
    """Normalise a folder path: trim, collapse slashes, cap the depth."""
    parts = [re.sub(r"[\\/]+", " ", p).strip(" .\t") for p in str(path or "").split("/")]
    parts = [re.sub(r"\s+", " ", p)[:60] for p in parts if p.strip()]
    return "/".join(parts[:4]) or "Other"


def ancestors(path: str) -> List[str]:
    """"a/b/c" -> ["a", "a/b", "a/b/c"] — every folder that must exist."""
    parts = clean_path(path).split("/")
    return ["/".join(parts[:i + 1]) for i in range(len(parts))]


# -------------------------------------------------------- local near-duplicate

_WORD_RE = re.compile(r"[^\w\s]+", re.UNICODE)


def fingerprint(text: str) -> str:
    """64-bit simhash over 4-word shingles. Local, free, good enough to say
    'this looks like the same document under a different name'."""
    norm = _WORD_RE.sub(" ", (text or "").lower())
    words = norm.split()
    if len(words) < 4:
        return ""
    shingles = {" ".join(words[i:i + 4]) for i in range(len(words) - 3)}
    if not shingles:
        return ""
    vec = [0] * 64
    for sh in shingles:
        h = int.from_bytes(hashlib.blake2b(sh.encode("utf-8"), digest_size=8).digest(), "big")
        for b in range(64):
            vec[b] += 1 if (h >> b) & 1 else -1
    out = 0
    for b in range(64):
        if vec[b] > 0:
            out |= (1 << b)
    return f"{out:016x}"


def similarity(a: str, b: str) -> int:
    """Percentage similarity of two fingerprints (0-100)."""
    if not a or not b or len(a) != 16 or len(b) != 16:
        return 0
    try:
        dist = bin(int(a, 16) ^ int(b, 16)).count("1")
    except ValueError:
        return 0
    return int(round((64 - dist) / 64 * 100))


class VaultStore:
    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path or get_settings().storage.sqlite_db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._connect() as conn:
            conn.executescript(_SCHEMA)
            self._migrate(conn)
            self._ensure_fts(conn)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    # ---------------------------------------------------------------- schema

    def _migrate(self, conn: sqlite3.Connection) -> None:
        have = {r["name"] for r in conn.execute("PRAGMA table_info(vault_docs)")}
        for table, col, decl in _ADDED_COLUMNS:
            if col not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
        # Older rows were filed into flat folder names; those are valid paths.

    _FTS_COLUMNS = ("doc_id", "title", "doc_type", "folder", "parties", "doc_number",
                    "keywords", "tags", "client", "case_number", "orig_name", "body")

    def _ensure_fts(self, conn: sqlite3.Connection) -> None:
        """FTS5 index mirroring the searchable columns. Falls back silently to
        LIKE search if this build of SQLite has no FTS5.

        If the indexed columns have changed since the table was built, it is
        dropped and rebuilt from vault_docs — the index is derived data, so
        rebuilding is always safe.
        """
        self.fts = False
        try:
            have = [r["name"] for r in conn.execute("PRAGMA table_info(vault_fts)")]
            if have and tuple(have) != self._FTS_COLUMNS:
                conn.execute("DROP TABLE vault_fts")
            conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS vault_fts USING fts5("
                "doc_id UNINDEXED, title, doc_type, folder, parties, doc_number, "
                "keywords, tags, client, case_number, orig_name, body, "
                "tokenize='unicode61')")
            self.fts = True
        except sqlite3.OperationalError:
            return
        n = conn.execute("SELECT COUNT(*) c FROM vault_fts").fetchone()["c"]
        d = conn.execute("SELECT COUNT(*) c FROM vault_docs").fetchone()["c"]
        if d and not n:                       # first run, or after a rebuild
            for r in conn.execute("SELECT * FROM vault_docs"):
                self._fts_write(conn, dict(r))

    def _fts_write(self, conn: sqlite3.Connection, rec: Dict[str, Any]) -> None:
        if not getattr(self, "fts", False):
            return
        conn.execute("DELETE FROM vault_fts WHERE doc_id = ?", (rec["id"],))
        conn.execute(
            "INSERT INTO vault_fts (doc_id,title,doc_type,folder,parties,doc_number,"
            "keywords,tags,client,case_number,orig_name,body) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (rec["id"], rec.get("title") or "", rec.get("doc_type") or "",
             rec.get("folder") or "", _as_text(rec.get("parties")),
             rec.get("doc_number") or "", _as_text(rec.get("keywords")),
             _as_text(rec.get("tags")), rec.get("client") or "",
             rec.get("case_number") or "", rec.get("orig_name") or "",
             rec.get("body") or ""))

    # ----------------------------------------------------------------- write

    def add(self, user_id: str, meta: Dict[str, Any], *, orig_path: str,
            orig_name: str, sha256: str, body: str, pages: int,
            mime: str = "", size_bytes: int = 0, ext: str = "",
            text_source: str = "", ocr_pages: int = 0, file_path: str = "",
            status: str = "indexed", uploaded_by: str = "", tokens_used: int = 0,
            group_id: Optional[str] = None,
            change_note: str = "") -> Dict[str, Any]:
        did = "v_" + uuid.uuid4().hex[:12]
        version = 1
        if group_id:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT MAX(version) AS v FROM vault_docs WHERE group_id = ?",
                    (group_id,)).fetchone()
            version = int((row["v"] or 0)) + 1
        else:
            group_id = "g_" + uuid.uuid4().hex[:10]

        folder = clean_path(meta.get("folder") or "Other")
        rec = {
            "id": did, "user_id": user_id, "group_id": group_id, "version": version,
            "title": (meta.get("title") or "Untitled document")[:250],
            "doc_type": meta.get("doc_type") or "Document",
            "folder": folder,
            "parties": json.dumps(meta.get("parties") or [], ensure_ascii=False),
            "doc_number": meta.get("doc_number") or "",
            "issue_date": meta.get("issue_date") or "",
            "expiry_date": meta.get("expiry_date") or "",
            "keywords": json.dumps(meta.get("keywords") or [], ensure_ascii=False),
            "tags": json.dumps(meta.get("tags") or [], ensure_ascii=False),
            "language": meta.get("language") or "",
            "pages": int(pages), "file_path": file_path, "sha256": sha256,
            "body": (body or "")[:200000], "created_at": _now(),
            "orig_path": orig_path, "orig_name": orig_name, "mime": mime,
            "size_bytes": int(size_bytes), "ext": ext,
            "text_source": text_source, "ocr_pages": int(ocr_pages),
            "status": status, "error": "", "archived": 0,
            "simhash": fingerprint(body), "uploaded_by": uploaded_by,
            "tokens_used": int(tokens_used), "change_note": change_note,
            "client": meta.get("client") or "",
            "case_number": meta.get("case_number") or "",
            "property_number": meta.get("property_number") or "",
            "amount": meta.get("amount") or "",
            "address": meta.get("address") or "",
            "court": meta.get("court") or "",
            "issuer": meta.get("issuer") or "",
        }
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO vault_docs ({}) VALUES ({})".format(
                    ", ".join(rec), ", ".join("?" * len(rec))), list(rec.values()))
            self._fts_write(conn, rec)
        self.ensure_folder(user_id, folder, source=meta.get("folder_source") or "ai")
        return self.get(did) or rec

    # ------------------------------------------------------------------ read

    def _row(self, r: sqlite3.Row, *, with_body: bool = False) -> Dict[str, Any]:
        d = dict(r)
        for k in _JSON_FIELDS:
            try:
                d[k] = json.loads(d.get(k) or "[]")
            except (json.JSONDecodeError, TypeError):
                d[k] = []
        if not with_body:
            d.pop("body", None)
        return d

    def get(self, did: str, *, with_body: bool = False) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            r = conn.execute("SELECT * FROM vault_docs WHERE id = ?", (did,)).fetchone()
        return self._row(r, with_body=with_body) if r else None

    def owner_of(self, did: str) -> Optional[str]:
        with self._connect() as conn:
            r = conn.execute("SELECT user_id FROM vault_docs WHERE id = ?", (did,)).fetchone()
        return r["user_id"] if r else None

    def find_duplicate(self, user_id: str, sha256: str) -> Optional[Dict[str, Any]]:
        """Exact match on the source bytes — the free 'already indexed' check."""
        with self._connect() as conn:
            r = conn.execute(
                "SELECT * FROM vault_docs WHERE user_id = ? AND sha256 = ? "
                "ORDER BY version DESC LIMIT 1", (user_id, sha256)).fetchone()
        return self._row(r) if r else None

    def find_similar(self, user_id: str, body: str,
                     threshold: int = 85) -> Optional[Dict[str, Any]]:
        """Nearest existing record by content fingerprint. No AI involved."""
        fp = fingerprint(body)
        if not fp:
            return None
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM vault_docs WHERE user_id = ? AND simhash != '' "
                "AND archived = 0", (user_id,)).fetchall()
        best, score = None, 0
        for r in rows:
            s = similarity(fp, r["simhash"])
            if s > score:
                best, score = r, s
        if best is not None and score >= threshold:
            d = self._row(best)
            d["similarity"] = score
            return d
        return None

    def search(self, user_id: str, q: str = "", folder: str = "",
               doc_type: str = "", client: str = "", status: str = "",
               archived: bool = False, limit: int = 200) -> List[Dict[str, Any]]:
        """Full-text search (FTS5) with a LIKE fallback, plus filters.

        `folder` matches the folder and everything nested beneath it.
        """
        where = ["user_id = ?", "archived = ?"]
        params: List[Any] = [user_id, 1 if archived else 0]
        if folder:
            f = clean_path(folder)
            where.append("(folder = ? OR folder LIKE ?)")
            params += [f, f + "/%"]
        if doc_type:
            where.append("doc_type = ?"); params.append(doc_type)
        if client:
            where.append("client = ?"); params.append(client)
        if status:
            where.append("status = ?"); params.append(status)

        ids: Optional[List[str]] = None
        if q:
            ids = self._fts_ids(user_id, q)
        if ids is not None:
            if not ids:
                return []
            where.append("id IN (%s)" % ",".join("?" * len(ids)))
            params += ids
            order = "CASE id %s END" % " ".join(
                f"WHEN ? THEN {i}" for i in range(len(ids)))
            params += ids
        elif q:
            like = f"%{q}%"
            where.append("(title LIKE ? OR doc_type LIKE ? OR parties LIKE ? OR "
                         "doc_number LIKE ? OR keywords LIKE ? OR tags LIKE ? OR "
                         "client LIKE ? OR case_number LIKE ? OR orig_name LIKE ? "
                         "OR body LIKE ?)")
            params += [like] * 10
            order = "created_at DESC"
        else:
            order = "created_at DESC"

        sql = (f"SELECT * FROM vault_docs WHERE {' AND '.join(where)} "
               f"ORDER BY {order} LIMIT ?")
        params.append(limit)
        with self._connect() as conn:
            return [self._row(r) for r in conn.execute(sql, params).fetchall()]

    def _fts_ids(self, user_id: str, q: str) -> Optional[List[str]]:
        """Ranked doc ids for a query, or None to fall back to LIKE."""
        if not getattr(self, "fts", False):
            return None
        terms = [t for t in re.split(r"\s+", q.strip()) if t]
        if not terms:
            return None
        # Quote every term so punctuation can't break the FTS grammar; prefix
        # match the last one so search-as-you-type feels live.
        expr = " ".join('"%s"' % t.replace('"', '""') for t in terms[:-1])
        last = '"%s"*' % terms[-1].replace('"', '""')
        expr = (expr + " " + last).strip()
        try:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT f.doc_id FROM vault_fts f JOIN vault_docs d ON d.id = f.doc_id "
                    "WHERE vault_fts MATCH ? AND d.user_id = ? ORDER BY bm25(vault_fts) LIMIT 200",
                    (expr, user_id)).fetchall()
            return [r["doc_id"] for r in rows]
        except sqlite3.OperationalError:
            return None

    def folder_counts(self, user_id: str) -> Dict[str, int]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT folder, COUNT(*) c FROM vault_docs WHERE user_id = ? "
                "AND archived = 0 GROUP BY folder", (user_id,)).fetchall()
        return {r["folder"]: r["c"] for r in rows}

    def facets(self, user_id: str) -> Dict[str, List[Dict[str, Any]]]:
        """Counts for the Type / Client views."""
        out: Dict[str, List[Dict[str, Any]]] = {}
        with self._connect() as conn:
            for key, col in (("types", "doc_type"), ("clients", "client")):
                rows = conn.execute(
                    f"SELECT {col} v, COUNT(*) c FROM vault_docs WHERE user_id = ? "
                    f"AND archived = 0 AND {col} != '' GROUP BY {col} ORDER BY c DESC",
                    (user_id,)).fetchall()
                out[key] = [{"value": r["v"], "count": r["c"]} for r in rows]
        return out

    def expiring(self, user_id: str, within_days: int = 90) -> List[Dict[str, Any]]:
        """Records with an expiry date in the past or coming up soon."""
        from ..core.clock import today as _today
        today = _today()
        limit = (today + timedelta(days=within_days)).isoformat()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM vault_docs WHERE user_id = ? AND expiry_date != '' "
                "AND archived = 0 AND expiry_date <= ? ORDER BY expiry_date",
                (user_id, limit)).fetchall()
        out = []
        for r in rows:
            d = self._row(r)
            try:
                d["days_left"] = (date.fromisoformat(d["expiry_date"]) - today).days
            except ValueError:
                continue
            out.append(d)
        return out

    def versions(self, group_id: str) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM vault_docs WHERE group_id = ? ORDER BY version DESC",
                (group_id,)).fetchall()
        return [self._row(r) for r in rows]

    def update(self, did: str, user_id: str, **fields) -> bool:
        sets, params = [], []
        for k, v in fields.items():
            if k not in EDITABLE:
                continue
            if k in _JSON_FIELDS:
                v = json.dumps(v if isinstance(v, list) else [v], ensure_ascii=False)
            elif k == "folder":
                v = clean_path(v)
            sets.append(f"{k} = ?")
            params.append(v)
        if not sets:
            return False
        params += [did, user_id]
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                f"UPDATE vault_docs SET {', '.join(sets)} WHERE id = ? AND user_id = ?",
                params)
            ok = cur.rowcount > 0
            if ok:
                r = conn.execute("SELECT * FROM vault_docs WHERE id = ?", (did,)).fetchone()
                self._fts_write(conn, dict(r))
        if ok and fields.get("folder"):
            self.ensure_folder(user_id, clean_path(fields["folder"]), source="user")
        return ok

    def set_status(self, did: str, status: str, error: str = "") -> None:
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE vault_docs SET status = ?, error = ? WHERE id = ?",
                         (status, error, did))

    def set_archived(self, did: str, user_id: str, archived: bool) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE vault_docs SET archived = ? WHERE id = ? AND user_id = ?",
                (1 if archived else 0, did, user_id))
            return cur.rowcount > 0

    def delete(self, did: str, user_id: str) -> bool:
        rec = self.get(did)
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM vault_docs WHERE id = ? AND user_id = ?", (did, user_id))
            ok = cur.rowcount > 0
            if ok:
                conn.execute("DELETE FROM vault_fts WHERE doc_id = ?", (did,))
        if ok and rec:
            for key in ("file_path", "orig_path"):
                if rec.get(key):
                    try:
                        Path(rec[key]).unlink(missing_ok=True)
                    except OSError:
                        pass
        return ok

    # --------------------------------------------------------------- folders

    def seed_folders(self, user_id: str) -> None:
        with self._connect() as conn:
            n = conn.execute("SELECT COUNT(*) c FROM vault_folders WHERE user_id = ?",
                             (user_id,)).fetchone()["c"]
        if n:
            return
        for f in FOLDERS:
            self.ensure_folder(user_id, f, source="default")

    def ensure_folder(self, user_id: str, path: str, source: str = "user") -> None:
        """Create the folder and every parent above it if they are missing."""
        with self._lock, self._connect() as conn:
            for p in ancestors(path):
                conn.execute(
                    "INSERT OR IGNORE INTO vault_folders (id,user_id,path,source,created_at)"
                    " VALUES (?,?,?,?,?)",
                    ("f_" + uuid.uuid4().hex[:10], user_id, p, source, _now()))

    def folders(self, user_id: str) -> List[Dict[str, Any]]:
        self.seed_folders(user_id)
        counts = self.folder_counts(user_id)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM vault_folders WHERE user_id = ? ORDER BY path",
                (user_id,)).fetchall()
        out = []
        for r in rows:
            p = r["path"]
            direct = counts.get(p, 0)
            total = sum(c for f, c in counts.items() if f == p or f.startswith(p + "/"))
            out.append({"path": p, "name": p.split("/")[-1], "depth": p.count("/"),
                        "source": r["source"], "count": direct, "total": total})
        # Folders that only exist because a document points at them.
        known = {r["path"] for r in rows}
        for f in counts:
            for a in ancestors(f):
                if a not in known:
                    known.add(a)
                    total = sum(c for k, c in counts.items() if k == a or k.startswith(a + "/"))
                    out.append({"path": a, "name": a.split("/")[-1], "depth": a.count("/"),
                                "source": "ai", "count": counts.get(a, 0), "total": total})
        return sorted(out, key=lambda x: x["path"])

    def rename_folder(self, user_id: str, old: str, new: str) -> int:
        old, new = clean_path(old), clean_path(new)
        if not old or not new or old == new:
            return 0
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, folder FROM vault_docs WHERE user_id = ? AND "
                "(folder = ? OR folder LIKE ?)", (user_id, old, old + "/%")).fetchall()
            for r in rows:
                nf = new + r["folder"][len(old):]
                conn.execute("UPDATE vault_docs SET folder = ? WHERE id = ?", (nf, r["id"]))
                doc = conn.execute("SELECT * FROM vault_docs WHERE id = ?",
                                   (r["id"],)).fetchone()
                self._fts_write(conn, dict(doc))
            fr = conn.execute(
                "SELECT id, path FROM vault_folders WHERE user_id = ? AND "
                "(path = ? OR path LIKE ?)", (user_id, old, old + "/%")).fetchall()
            for r in fr:
                np = new + r["path"][len(old):]
                conn.execute("UPDATE OR IGNORE vault_folders SET path = ? WHERE id = ?",
                             (np, r["id"]))
        self.ensure_folder(user_id, new, source="user")
        return len(rows)

    def delete_folder(self, user_id: str, path: str, move_to: str = "Other") -> int:
        path, move_to = clean_path(path), clean_path(move_to)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id FROM vault_docs WHERE user_id = ? AND (folder = ? OR folder LIKE ?)",
                (user_id, path, path + "/%")).fetchall()
            for r in rows:
                conn.execute("UPDATE vault_docs SET folder = ? WHERE id = ?",
                             (move_to, r["id"]))
                doc = conn.execute("SELECT * FROM vault_docs WHERE id = ?",
                                   (r["id"],)).fetchone()
                self._fts_write(conn, dict(doc))
            conn.execute(
                "DELETE FROM vault_folders WHERE user_id = ? AND (path = ? OR path LIKE ?)",
                (user_id, path, path + "/%"))
        self.ensure_folder(user_id, move_to, source="user")
        return len(rows)

    # ----------------------------------------------------------------- usage

    def storage_used(self, user_id: str) -> int:
        with self._connect() as conn:
            r = conn.execute(
                "SELECT COALESCE(SUM(size_bytes),0) s FROM vault_docs WHERE user_id = ?",
                (user_id,)).fetchone()
        return int(r["s"] or 0)

    def counts_since(self, user_id: str, since_iso: str) -> Dict[str, int]:
        """Uploads and AI pages used since a point in time.

        Uploads are counted from the append-only audit log, not from live rows:
        counting rows would let someone delete a document to win back their daily
        allowance. AI pages are counted from the documents themselves, because
        those were paid for in tokens at the time and the wallet is the real cost
        control — freeing the day's allowance by deleting is not a loophole worth
        closing at the price of a second log.
        """
        with self._connect() as conn:
            docs = conn.execute(
                "SELECT COUNT(*) c FROM vault_audit WHERE user_id = ? AND action = 'upload' "
                "AND doc_id != '' AND created_at >= ?", (user_id, since_iso)).fetchone()["c"]
            ai = conn.execute(
                "SELECT COALESCE(SUM(ocr_pages),0) p FROM vault_docs "
                "WHERE user_id = ? AND created_at >= ?", (user_id, since_iso)).fetchone()["p"]
        return {"docs": int(docs or 0), "ai_pages": int(ai or 0)}

    # ----------------------------------------------------------------- audit

    def log(self, user_id: str, action: str, doc_id: str = "",
            detail: str = "", ip: str = "") -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO vault_audit (user_id,doc_id,action,detail,ip,created_at)"
                " VALUES (?,?,?,?,?,?)",
                (user_id, doc_id, action, detail[:500], ip, _now()))

    def audit(self, user_id: str, doc_id: str = "", limit: int = 200) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM vault_audit WHERE user_id = ?"
        params: List[Any] = [user_id]
        if doc_id:
            sql += " AND doc_id = ?"; params.append(doc_id)
        sql += " ORDER BY id DESC LIMIT ?"; params.append(limit)
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]


def _as_text(v: Any) -> str:
    if isinstance(v, list):
        return " ".join(str(x) for x in v)
    if isinstance(v, str) and v.startswith("["):
        try:
            return " ".join(str(x) for x in json.loads(v))
        except (json.JSONDecodeError, TypeError):
            return v
    return str(v or "")


_singleton: Optional[VaultStore] = None


def get_vault() -> VaultStore:
    global _singleton
    if _singleton is None:
        _singleton = VaultStore()
    return _singleton
