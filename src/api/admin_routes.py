"""
Admin panel + user-management API.

All endpoints require an authenticated admin (see admin_required). Lets the
owner list users, activate/deactivate, change doc limits (incl. unlimited),
reset usage, toggle admin, create accounts, and delete users.
"""
from __future__ import annotations

import logging

from datetime import datetime

from flask import Blueprint, jsonify, render_template, request

from ..auth import admin_required, current_user, get_users
from ..auth.users import UNLIMITED
from ..core.usage import get_usage

logger = logging.getLogger(__name__)
admin_bp = Blueprint("admin", __name__)


def _public(u: dict) -> dict:
    """User dict without the password hash, plus a derived 'remaining'."""
    users = get_users()
    rem = users.remaining(u)
    return {
        "id": u["id"],
        "email": u["email"],
        "name": u.get("name"),
        "phone": u.get("phone", ""),
        "provider": u.get("auth_provider", "password"),
        "is_admin": bool(u.get("is_admin")),
        "active": bool(u.get("active", True)),
        "doc_limit": u.get("doc_limit"),
        "unlimited": u.get("doc_limit") == UNLIMITED,
        "docs_used": u.get("docs_used", 0),
        "tokens": int(u.get("tokens", 0)),
        "remaining": rem,
        "created_at": u.get("created_at"),
        "last_login": u.get("last_login"),
    }


@admin_bp.get("/admin")
@admin_required
def admin_page():
    return render_template("admin.html", me=current_user())


@admin_bp.get("/api/admin/users")
@admin_required
def list_users():
    users = get_users()
    return jsonify({"users": [_public(u) for u in users.list_users()]})


@admin_bp.get("/api/admin/usage")
@admin_required
def usage():
    u = get_usage()
    users = get_users()
    name_map = {x["id"]: (x.get("name") or x["email"]) for x in users.list_users()}
    month = datetime.utcnow().strftime("%Y-%m")
    by_user = []
    for row in u.by_user():
        uid = row.get("user_id")
        row["name"] = name_map.get(uid, "(unknown)") if uid else "(system / background)"
        by_user.append(row)
    return jsonify({
        "totals": u.totals(),
        "this_month": u.totals(month_prefix=month),
        "by_user": by_user,
        "by_kind": u.by_kind(),
    })


# ------------------------------------------------------- token management

@admin_bp.get("/api/admin/tokens")
@admin_required
def token_config():
    from ..core.tokens import get_config
    return jsonify(get_config())


@admin_bp.put("/api/admin/tokens")
@admin_required
def token_config_save():
    """Update token pricing without a code change."""
    from ..core.tokens import get_config, save_config
    data = request.get_json(silent=True) or {}
    cfg = dict(get_config())
    if isinstance(data.get("feature_costs"), dict):
        costs = dict(cfg["feature_costs"])
        for k, v in data["feature_costs"].items():
            try:
                costs[k] = max(0, int(v))
            except (TypeError, ValueError):
                return jsonify({"error": f"'{k}' must be a whole number"}), 400
        cfg["feature_costs"] = costs
    for key in ("welcome_tokens", "existing_user_grant", "min_recharge_inr", "low_balance_threshold"):
        if key in data:
            try:
                cfg[key] = max(0, int(data[key]))
            except (TypeError, ValueError):
                return jsonify({"error": f"'{key}' must be a whole number"}), 400
    if isinstance(data.get("vault_limits"), dict):
        limits = dict(cfg.get("vault_limits", {}))
        for k, v in data["vault_limits"].items():
            try:
                limits[k] = max(1, int(v))
            except (TypeError, ValueError):
                return jsonify({"error": f"Vault limit '{k}' must be a whole number"}), 400
        cfg["vault_limits"] = limits
    if isinstance(data.get("packs"), list):
        cfg["packs"] = data["packs"]
    return jsonify(save_config(cfg))


@admin_bp.get("/api/admin/wallet/transactions")
@admin_required
def wallet_txns():
    from ..storage.wallet import get_wallet
    users = get_users()
    names = {u["id"]: (u.get("name") or u["email"]) for u in users.list_users()}
    rows = get_wallet().all_transactions(limit=200)
    for r in rows:
        r["user"] = names.get(r.get("user_id"), "(unknown)")
    return jsonify({"transactions": rows})


@admin_bp.post("/api/admin/users/<uid>/tokens")
@admin_required
def adjust_tokens(uid: str):
    """Manually credit (positive) or debit (negative) a user's wallet."""
    from ..storage.wallet import get_wallet
    if not get_users().get_by_id(uid):
        return jsonify({"error": "User not found"}), 404
    data = request.get_json(silent=True) or {}
    try:
        delta = int(data.get("delta"))
    except (TypeError, ValueError):
        return jsonify({"error": "delta must be a whole number"}), 400
    if delta == 0:
        return jsonify({"error": "delta must not be zero"}), 400
    note = (data.get("note") or "").strip() or ("Admin credit" if delta > 0 else "Admin debit")
    bal = get_wallet().adjust(uid, delta, note)
    return jsonify({"balance": bal})


@admin_bp.post("/api/admin/users")
@admin_required
def create_user():
    data = request.get_json(silent=True) or {}
    try:
        u = get_users().create_user(
            email=(data.get("email") or "").strip(),
            name=(data.get("name") or "").strip(),
            password=data.get("password") or "",
            is_admin=bool(data.get("is_admin")),
            doc_limit=data.get("doc_limit"),
            phone=(data.get("phone") or "").strip(),
        )
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"user": _public(u)}), 201


@admin_bp.patch("/api/admin/users/<uid>")
@admin_required
def update_user(uid: str):
    users = get_users()
    target = users.get_by_id(uid)
    if not target:
        return jsonify({"error": "User not found"}), 404
    data = request.get_json(silent=True) or {}
    me = current_user()

    # Guard: don't let an admin lock themselves out.
    if uid == me["id"] and ("active" in data or "is_admin" in data):
        if data.get("active") is False or data.get("is_admin") is False:
            return jsonify({"error": "You can't deactivate or de-admin yourself"}), 400

    if "active" in data:
        users.set_active(uid, bool(data["active"]))
    if "is_admin" in data:
        users.set_admin(uid, bool(data["is_admin"]))
    if "doc_limit" in data:
        try:
            users.set_doc_limit(uid, int(data["doc_limit"]))
        except (TypeError, ValueError):
            return jsonify({"error": "doc_limit must be an integer (-1 = unlimited)"}), 400
    if data.get("unlimited") is True:
        users.set_doc_limit(uid, UNLIMITED)
    if data.get("reset_usage") is True:
        users.reset_usage(uid)
    if data.get("password"):
        try:
            users.set_password(uid, data["password"])
        except ValueError as e:
            return jsonify({"error": str(e)}), 400

    return jsonify({"user": _public(users.get_by_id(uid))})


@admin_bp.delete("/api/admin/users/<uid>")
@admin_required
def delete_user(uid: str):
    if uid == current_user()["id"]:
        return jsonify({"error": "You can't delete your own account"}), 400
    ok = get_users().delete_user(uid)
    if not ok:
        return jsonify({"error": "User not found"}), 404
    return jsonify({"deleted": uid})
