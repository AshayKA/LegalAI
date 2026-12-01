"""
JSON-backed user store.

A single JSON file (data/users.json) holds every account. This mirrors the
rest of the app's "filesystem is the database" philosophy — no SQL, no server.
Thread-safe via a process-wide lock (the app is single-process / threaded).

User record shape:
    {
      "id":          "u_xxx",
      "email":       "person@example.com",   # unique, lowercased, = login id
      "name":        "Person Name",
      "password_hash": "<werkzeug pbkdf2 hash>",
      "is_admin":    false,
      "active":      true,
      "doc_limit":   5,            # max documents this user may analyze
      "docs_used":   0,            # successful analyses so far
      "created_at":  "ISO-8601",
      "last_login":  "ISO-8601" | null
    }
"""
from __future__ import annotations

import json
import logging
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from werkzeug.security import check_password_hash, generate_password_hash

from ..config import get_settings

logger = logging.getLogger(__name__)

UNLIMITED = -1  # sentinel doc_limit meaning "no cap"


def _now() -> str:
    return datetime.utcnow().isoformat(timespec="seconds")


def normalize_phone(phone: str) -> str:
    """Light-touch phone normalization: keep digits and a single leading '+'.

    We deliberately do NOT hard-validate (international formats vary). We just
    strip spaces/dashes so admins get a clean, callable number.
    """
    raw = (phone or "").strip()
    if not raw:
        return ""
    plus = raw.startswith("+")
    digits = "".join(ch for ch in raw if ch.isdigit())
    return ("+" + digits) if plus else digits


class UserStore:
    def __init__(self, path: Optional[Path] = None):
        s = get_settings()
        self.path = Path(path or s.auth.users_json_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._default_limit = s.auth.free_doc_limit
        if not self.path.exists():
            self._write({"users": []})
        self._seed_admin()
        self._migrate_tokens()

    # ----------------------------------------------------------- persistence

    def _read(self) -> Dict[str, Any]:
        try:
            with self.path.open("r", encoding="utf-8") as fh:
                return json.load(fh)
        except (json.JSONDecodeError, FileNotFoundError):
            return {"users": []}

    def _write(self, data: Dict[str, Any]) -> None:
        # atomic write: temp file + replace
        tmp = self.path.with_suffix(".json.tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
        tmp.replace(self.path)

    # ------------------------------------------------------------- seeding

    def _seed_admin(self) -> None:
        """Create the bootstrap admin account on first run if absent."""
        s = get_settings().auth
        if not s.admin_email:
            return
        with self._lock:
            data = self._read()
            if any(u["email"] == s.admin_email.lower() for u in data["users"]):
                return
            data["users"].append({
                "id": "u_admin",
                "email": s.admin_email.lower(),
                "name": "Administrator",
                "password_hash": generate_password_hash(s.admin_password),
                "is_admin": True,
                "active": True,
                "doc_limit": UNLIMITED,
                "docs_used": 0,
                "created_at": _now(),
                "last_login": None,
            })
            self._write(data)
            logger.info("Seeded admin account: %s", s.admin_email.lower())

    def _migrate_tokens(self) -> None:
        """Give a one-time token grant to accounts created before the wallet."""
        from ..core.tokens import existing_user_grant
        with self._lock:
            data = self._read()
            changed = False
            grant = existing_user_grant()
            for u in data["users"]:
                if "tokens" not in u:
                    u["tokens"] = grant
                    changed = True
            if changed:
                self._write(data)
                logger.info("Migrated wallet: granted %d tokens to existing users", grant)

    # --------------------------------------------------------------- lookups

    def get_by_id(self, uid: Optional[str]) -> Optional[Dict[str, Any]]:
        if not uid:
            return None
        for u in self._read()["users"]:
            if u["id"] == uid:
                return u
        return None

    def get_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        email = (email or "").strip().lower()
        for u in self._read()["users"]:
            if u["email"] == email:
                return u
        return None

    def list_users(self) -> List[Dict[str, Any]]:
        users = self._read()["users"]
        return sorted(users, key=lambda u: u.get("created_at", ""), reverse=True)

    # ------------------------------------------------------------ mutations

    def create_user(
        self,
        email: str,
        name: str,
        password: str,
        is_admin: bool = False,
        doc_limit: Optional[int] = None,
        phone: str = "",
    ) -> Dict[str, Any]:
        email = (email or "").strip().lower()
        if not email or "@" not in email:
            raise ValueError("A valid email is required")
        if len(password or "") < 6:
            raise ValueError("Password must be at least 6 characters")
        phone = normalize_phone(phone)
        if phone and len(phone.lstrip("+")) < 7:
            raise ValueError("Please enter a valid phone number")
        with self._lock:
            data = self._read()
            if any(u["email"] == email for u in data["users"]):
                raise ValueError("An account with this email already exists")
            from ..core.tokens import welcome_tokens
            user = {
                "id": "u_" + uuid.uuid4().hex[:12],
                "email": email,
                "name": (name or email.split("@")[0]).strip(),
                "phone": phone,
                "password_hash": generate_password_hash(password),
                "is_admin": bool(is_admin),
                "active": True,
                "doc_limit": self._default_limit if doc_limit is None else doc_limit,
                "docs_used": 0,
                "tokens": welcome_tokens(),
                "auth_provider": "password",
                "created_at": _now(),
                "last_login": None,
            }
            data["users"].append(user)
            self._write(data)
            logger.info("Created user %s (admin=%s)", email, is_admin)
            return user

    def get_or_create_oauth_user(
        self, email: str, name: str, provider: str = "google",
    ) -> Dict[str, Any]:
        """Find a user by email or create one for an OAuth (e.g. Google) login.

        OAuth users get a random unusable password and are pre-verified.
        """
        import secrets
        email = (email or "").strip().lower()
        if not email or "@" not in email:
            raise ValueError("Google did not return a valid email")
        existing = self.get_by_email(email)
        if existing:
            return existing
        with self._lock:
            data = self._read()
            existing = next((u for u in data["users"] if u["email"] == email), None)
            if existing:
                return existing
            from ..core.tokens import welcome_tokens
            user = {
                "id": "u_" + uuid.uuid4().hex[:12],
                "email": email,
                "name": (name or email.split("@")[0]).strip(),
                "phone": "",  # collected on next login via the profile prompt
                "password_hash": generate_password_hash(secrets.token_hex(24)),
                "is_admin": False,
                "active": True,
                "doc_limit": self._default_limit,
                "docs_used": 0,
                "tokens": welcome_tokens(),
                "auth_provider": provider,
                "created_at": _now(),
                "last_login": None,
            }
            data["users"].append(user)
            self._write(data)
            logger.info("Created OAuth user %s via %s", email, provider)
            return user

    def verify_credentials(self, email: str, password: str) -> Optional[Dict[str, Any]]:
        user = self.get_by_email(email)
        if not user:
            return None
        if not check_password_hash(user["password_hash"], password or ""):
            return None
        return user

    def _update(self, uid: str, **fields) -> Optional[Dict[str, Any]]:
        with self._lock:
            data = self._read()
            for u in data["users"]:
                if u["id"] == uid:
                    u.update(fields)
                    self._write(data)
                    return u
            return None

    def touch_login(self, uid: str) -> None:
        self._update(uid, last_login=_now())

    def set_active(self, uid: str, active: bool) -> Optional[Dict[str, Any]]:
        return self._update(uid, active=bool(active))

    def set_admin(self, uid: str, is_admin: bool) -> Optional[Dict[str, Any]]:
        return self._update(uid, is_admin=bool(is_admin))

    def set_doc_limit(self, uid: str, doc_limit: int) -> Optional[Dict[str, Any]]:
        return self._update(uid, doc_limit=int(doc_limit))

    def reset_usage(self, uid: str) -> Optional[Dict[str, Any]]:
        return self._update(uid, docs_used=0)

    def set_phone(self, uid: str, phone: str) -> Optional[Dict[str, Any]]:
        phone = normalize_phone(phone)
        if phone and len(phone.lstrip("+")) < 7:
            raise ValueError("Please enter a valid phone number")
        return self._update(uid, phone=phone)

    def set_password(self, uid: str, password: str) -> Optional[Dict[str, Any]]:
        if len(password or "") < 6:
            raise ValueError("Password must be at least 6 characters")
        return self._update(uid, password_hash=generate_password_hash(password))

    def delete_user(self, uid: str) -> bool:
        with self._lock:
            data = self._read()
            before = len(data["users"])
            data["users"] = [u for u in data["users"] if u["id"] != uid]
            if len(data["users"]) != before:
                self._write(data)
                return True
            return False

    # --------------------------------------------------------- wallet helpers

    @staticmethod
    def is_unlimited(user: Dict[str, Any]) -> bool:
        """Admins / comped accounts (doc_limit = -1) are never charged tokens."""
        return user.get("doc_limit", 0) == UNLIMITED

    @staticmethod
    def balance(user: Dict[str, Any]) -> int:
        return int(user.get("tokens", 0))

    def adjust_tokens(self, uid: str, delta: int) -> Optional[int]:
        """Atomically add (delta>0) or subtract (delta<0) tokens. Returns the new
        balance, or None if the user is missing. Never goes below zero."""
        with self._lock:
            data = self._read()
            for u in data["users"]:
                if u["id"] == uid:
                    u["tokens"] = max(0, int(u.get("tokens", 0)) + int(delta))
                    self._write(data)
                    return u["tokens"]
            return None

    # --------------------------------------------------------- quota helpers

    def remaining(self, user: Dict[str, Any]) -> Optional[int]:
        """Docs left, or None if unlimited."""
        if user.get("doc_limit", 0) == UNLIMITED:
            return None
        return max(0, int(user.get("doc_limit", 0)) - int(user.get("docs_used", 0)))

    def can_upload(self, user: Dict[str, Any]) -> bool:
        rem = self.remaining(user)
        return rem is None or rem > 0

    def increment_usage(self, uid: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            data = self._read()
            for u in data["users"]:
                if u["id"] == uid:
                    u["docs_used"] = int(u.get("docs_used", 0)) + 1
                    self._write(data)
                    return u
            return None


_singleton: Optional[UserStore] = None


def get_users() -> UserStore:
    global _singleton
    if _singleton is None:
        _singleton = UserStore()
    return _singleton
