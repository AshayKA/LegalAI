"""
Usage & cost ledger.

Records every LLM / embedding call (tokens + estimated INR cost), attributed to
the current user. Attribution uses a contextvar set per-request (and inside the
background upload worker), so the LLM client itself stays user-agnostic.

Recording is best-effort: any failure here must never break an AI call.
"""
from __future__ import annotations

import contextvars
import logging
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ..config import get_settings

logger = logging.getLogger(__name__)

# Set per request / per worker; read by record() when not passed explicitly.
_user_var: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("usage_user", default=None)
_kind_var: contextvars.ContextVar[str] = contextvars.ContextVar("usage_kind", default="other")


def set_usage_user(user_id: Optional[str]) -> None:
    _user_var.set(user_id)


def set_usage_kind(kind: str) -> None:
    _kind_var.set(kind or "other")


# Approximate prices in INR per 1,000,000 tokens: (input, output).
# These are ESTIMATES for budgeting — update from the provider's pricing page.
# Matched by substring against the model name (first match wins).
PRICING_INR_PER_M: Dict[str, Tuple[float, float]] = {
    # Image models MUST come first: "gemini-2.5-flash" is a substring of
    # "gemini-2.5-flash-image" and would otherwise price a ~₹3.4 image as text.
    # ≈ $0.30/M in, $30/M out (an image is ~1,290 output tokens) at ₹88/$.
    "flash-image":           (26.0, 2640.0),
    "gemini-2.5-flash-lite": (8.0, 34.0),
    "gemini-2.5-flash":      (25.0, 210.0),
    "gemini-2.5-pro":        (105.0, 880.0),
    "gemini-embedding":      (12.0, 0.0),
    "text-embedding":        (1.7, 0.0),
    "gpt-4o-mini":           (12.6, 50.4),
    "gpt-4o":                (210.0, 840.0),
}
_DEFAULT_PRICE = (25.0, 210.0)


def price_for(model: str) -> Tuple[float, float]:
    m = (model or "").lower()
    for key, val in PRICING_INR_PER_M.items():
        if key in m:
            return val
    return _DEFAULT_PRICE


def estimate_cost_inr(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    pin, pout = price_for(model)
    return (prompt_tokens / 1_000_000) * pin + (completion_tokens / 1_000_000) * pout


_SCHEMA = """
CREATE TABLE IF NOT EXISTS usage_events (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id           TEXT,
    kind              TEXT,
    model             TEXT,
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cost_inr          REAL NOT NULL DEFAULT 0,
    created_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_usage_user ON usage_events(user_id);
CREATE INDEX IF NOT EXISTS idx_usage_created ON usage_events(created_at);
"""


class UsageTracker:
    def __init__(self, db_path: Optional[Path] = None):
        s = get_settings()
        self.db_path = Path(db_path or (s.storage.data_dir / "usage.db"))
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._conn() as c:
            c.executescript(_SCHEMA)

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(str(self.db_path), timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def record(
        self, model: str, prompt_tokens: int, completion_tokens: int,
        kind: Optional[str] = None, user_id: Optional[str] = None,
    ) -> None:
        try:
            uid = user_id if user_id is not None else _user_var.get()
            k = kind or _kind_var.get()
            cost = estimate_cost_inr(model, prompt_tokens or 0, completion_tokens or 0)
            with self._lock, self._conn() as c:
                c.execute(
                    "INSERT INTO usage_events "
                    "(user_id, kind, model, prompt_tokens, completion_tokens, cost_inr, created_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (uid, k, model, int(prompt_tokens or 0), int(completion_tokens or 0),
                     round(cost, 6), datetime.utcnow().isoformat(timespec="seconds")),
                )
        except Exception as e:  # never break an AI call over telemetry
            logger.debug("usage.record failed: %s", e)

    # ----------------------------------------------------------- aggregates

    def totals(self, month_prefix: Optional[str] = None) -> Dict[str, float]:
        sql = ("SELECT COUNT(*) calls, "
               "COALESCE(SUM(prompt_tokens),0) pin, "
               "COALESCE(SUM(completion_tokens),0) pout, "
               "COALESCE(SUM(cost_inr),0) cost FROM usage_events")
        params: list = []
        if month_prefix:
            sql += " WHERE created_at LIKE ?"
            params.append(month_prefix + "%")
        with self._conn() as c:
            r = c.execute(sql, params).fetchone()
        return {
            "calls": int(r["calls"] or 0),
            "prompt_tokens": int(r["pin"] or 0),
            "completion_tokens": int(r["pout"] or 0),
            "total_tokens": int((r["pin"] or 0) + (r["pout"] or 0)),
            "cost_inr": round(float(r["cost"] or 0), 2),
        }

    def by_user(self) -> List[Dict[str, object]]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT user_id, COUNT(*) calls, "
                "COALESCE(SUM(prompt_tokens+completion_tokens),0) tokens, "
                "COALESCE(SUM(cost_inr),0) cost "
                "FROM usage_events GROUP BY user_id ORDER BY cost DESC"
            ).fetchall()
        return [{
            "user_id": r["user_id"],
            "tokens": int(r["tokens"] or 0),
            "calls": int(r["calls"] or 0),
            "cost_inr": round(float(r["cost"] or 0), 2),
        } for r in rows]

    def by_kind(self) -> List[Dict[str, object]]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT kind, COUNT(*) calls, COALESCE(SUM(cost_inr),0) cost "
                "FROM usage_events GROUP BY kind ORDER BY cost DESC"
            ).fetchall()
        return [{"kind": r["kind"] or "other", "calls": int(r["calls"] or 0),
                 "cost_inr": round(float(r["cost"] or 0), 2)} for r in rows]


_singleton: Optional[UsageTracker] = None


def get_usage() -> UsageTracker:
    global _singleton
    if _singleton is None:
        _singleton = UsageTracker()
    return _singleton
