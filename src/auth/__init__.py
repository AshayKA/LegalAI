"""
Authentication package for Catalyst Legal AI.

JSON-backed user store + Flask-session auth + role/quota helpers. Kept
deliberately simple (single JSON file, signed-cookie sessions) to match the
single-machine, no-DB-server design of the rest of the app.
"""
from __future__ import annotations

import functools
from typing import Any, Callable, Dict, Optional

from flask import g, jsonify, redirect, request, session, url_for

from .users import UserStore, get_users

SESSION_USER_KEY = "uid"


def current_user() -> Optional[Dict[str, Any]]:
    """Return the logged-in user dict (fresh from the store) or None.

    Cached on flask.g for the duration of the request so repeated calls in
    templates/routes don't re-read the JSON file.
    """
    if "current_user" in g:
        return g.current_user
    uid = session.get(SESSION_USER_KEY)
    user = get_users().get_by_id(uid) if uid else None
    if user and not user.get("active", True):
        user = None  # deactivated mid-session → treat as logged out
    g.current_user = user
    return user


def login_user(user: Dict[str, Any]) -> None:
    session[SESSION_USER_KEY] = user["id"]
    session.permanent = True
    g.pop("current_user", None)


def logout_user() -> None:
    session.pop(SESSION_USER_KEY, None)
    g.pop("current_user", None)


def _wants_json() -> bool:
    return (
        request.path.startswith("/api/")
        or "application/json" in (request.headers.get("Accept") or "")
    )


def login_required(view: Callable) -> Callable:
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if not current_user():
            if _wants_json():
                return jsonify({"error": "Authentication required"}), 401
            return redirect(url_for("auth.login_page", next=request.path))
        return view(*args, **kwargs)
    return wrapped


def admin_required(view: Callable) -> Callable:
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        u = current_user()
        if not u:
            if _wants_json():
                return jsonify({"error": "Authentication required"}), 401
            return redirect(url_for("auth.login_page", next=request.path))
        if not u.get("is_admin"):
            if _wants_json():
                return jsonify({"error": "Admin access required"}), 403
            return ("Forbidden — admin access required", 403)
        return view(*args, **kwargs)
    return wrapped


__all__ = [
    "UserStore",
    "get_users",
    "current_user",
    "login_user",
    "logout_user",
    "login_required",
    "admin_required",
    "SESSION_USER_KEY",
]
