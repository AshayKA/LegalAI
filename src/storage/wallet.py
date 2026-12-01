"""
Wallet transaction log + charge/credit operations.

Balances live on the user record (users.json, field `tokens`); this module
records an auditable transaction for every change and exposes the charge/credit
helpers used by the AI features, referral rewards and the admin panel.
"""
from __future__ import annotations

import sqlite3
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..config import get_settings

_SCHEMA = """
CREATE TABLE IF NOT EXISTS wallet_txns (
    id            TEXT PRIMARY KEY,
    user_id       TEXT,
    ts            TEXT,
    kind          TEXT,     -- welcome | grant | recharge | debit | referral | refund | admin
    feature       TEXT,     -- feature key for debits, else ''
    tokens        INTEGER,  -- signed: +credit / -debit
    balance_after INTEGER,
    note          TEXT
);
CREATE INDEX IF NOT EXISTS idx_wallet_user ON wallet_txns(user_id, ts);
"""


def _now() -> str:
    return datetime.utcnow().isoformat(timespec="seconds")


class WalletService:
    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path or get_settings().storage.sqlite_db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._connect() as conn:
            conn.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    # ------------------------------------------------------------- core ops

    def _log(self, user_id: str, kind: str, feature: str, tokens: int,
             balance_after: int, note: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO wallet_txns (id, user_id, ts, kind, feature, tokens, balance_after, note) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ("w_" + uuid.uuid4().hex[:12], user_id, _now(), kind, feature,
                 int(tokens), int(balance_after), note[:300]),
            )

    def credit(self, user_id: str, tokens: int, kind: str = "recharge",
               note: str = "") -> Optional[int]:
        """Add tokens; returns the new balance."""
        from ..auth import get_users
        if tokens <= 0:
            return None
        bal = get_users().adjust_tokens(user_id, tokens)
        if bal is None:
            return None
        self._log(user_id, kind, "", tokens, bal, note)
        return bal

    def charge(self, user_id: str, tokens: int, feature: str,
               note: str = "") -> Optional[int]:
        """Deduct tokens for a feature; returns the new balance (assumes the
        caller already verified sufficiency)."""
        from ..auth import get_users
        if tokens <= 0:
            return get_users().balance(get_users().get_by_id(user_id) or {})
        bal = get_users().adjust_tokens(user_id, -tokens)
        if bal is None:
            return None
        self._log(user_id, "debit", feature, -tokens, bal, note)
        return bal

    def refund(self, user_id: str, tokens: int, feature: str,
               note: str = "refund") -> Optional[int]:
        from ..auth import get_users
        if tokens <= 0:
            return None
        bal = get_users().adjust_tokens(user_id, tokens)
        if bal is None:
            return None
        self._log(user_id, "refund", feature, tokens, bal, note)
        return bal

    def adjust(self, user_id: str, delta: int, note: str = "") -> Optional[int]:
        """Admin manual credit (delta>0) / debit (delta<0)."""
        from ..auth import get_users
        bal = get_users().adjust_tokens(user_id, delta)
        if bal is None:
            return None
        self._log(user_id, "admin", "", delta, bal, note or "Admin adjustment")
        return bal

    # --------------------------------------------------------------- reads

    def transactions(self, user_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT ts, kind, feature, tokens, balance_after, note FROM wallet_txns "
                "WHERE user_id = ? ORDER BY ts DESC LIMIT ?", (user_id, limit)).fetchall()
        return [dict(r) for r in rows]

    def all_transactions(self, limit: int = 200) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT user_id, ts, kind, feature, tokens, balance_after, note "
                "FROM wallet_txns ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]


def sufficient(user: Dict[str, Any], tokens: int) -> bool:
    """True if the user is unlimited or has at least `tokens` in their wallet."""
    from ..auth import get_users
    u = get_users()
    return u.is_unlimited(user) or u.balance(user) >= int(tokens)


def charge_user(user: Dict[str, Any], tokens: int, feature: str, note: str = "") -> int:
    """Charge a user for a feature unless they're unlimited. Returns new balance."""
    from ..auth import get_users
    u = get_users()
    if u.is_unlimited(user):
        return u.balance(user)
    return get_wallet().charge(user["id"], int(tokens), feature, note) or 0


_singleton: Optional[WalletService] = None


def get_wallet() -> WalletService:
    global _singleton
    if _singleton is None:
        _singleton = WalletService()
    return _singleton
