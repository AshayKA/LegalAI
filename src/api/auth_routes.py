"""
Authentication routes: login, signup, logout.

Pages render branded templates; the POST handlers accept either a normal form
post (redirect on success) or JSON (return JSON) so the same endpoints work for
the lightweight vanilla-JS front-end.
"""
from __future__ import annotations

import logging

import secrets
from urllib.parse import urlencode

import requests
from flask import (
    Blueprint, jsonify, redirect, render_template, request, session, url_for,
)
from itsdangerous import URLSafeTimedSerializer

from ..auth import current_user, get_users, login_user, logout_user
from ..auth.email import send_email
from ..auth.ratelimit import get_limiter
from ..config import get_settings
from ..storage.history import get_history

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"

logger = logging.getLogger(__name__)
auth_bp = Blueprint("auth", __name__)

# Brute-force protection: max attempts per IP per window.
_LOGIN_LIMIT = (10, 300)    # 10 attempts / 5 min
_SIGNUP_LIMIT = (5, 3600)   # 5 new accounts / hour


def _is_json_req() -> bool:
    return request.is_json or "application/json" in (request.headers.get("Accept") or "")


def _rate_limited(scope: str, limit: int, window: int):
    """Return a 429 response if the client IP is over the limit, else None."""
    key = f"{scope}:{request.remote_addr or 'unknown'}"
    if not get_limiter().allow(key, limit, window):
        msg = "Too many attempts. Please wait a few minutes and try again."
        if _is_json_req():
            return jsonify({"error": msg}), 429
        tmpl = "login.html" if scope == "login" else "signup.html"
        ctx = {"error": msg}
        if scope == "signup":
            ctx["free_limit"] = get_settings().auth.free_doc_limit
        return render_template(tmpl, **ctx), 429
    return None


def _safe_next(default: str = "/") -> str:
    nxt = request.args.get("next") or (request.get_json(silent=True) or {}).get("next") \
        or request.form.get("next") or default
    # only allow same-site relative paths
    return nxt if nxt.startswith("/") and not nxt.startswith("//") else default


@auth_bp.get("/login")
def login_page():
    if current_user():
        return redirect("/")
    return render_template("login.html", next=_safe_next())


@auth_bp.post("/login")
def login_submit():
    limited = _rate_limited("login", *_LOGIN_LIMIT)
    if limited:
        return limited
    data = request.get_json(silent=True) if request.is_json else request.form
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""
    users = get_users()
    user = users.verify_credentials(email, password)
    if not user:
        msg = "Incorrect email or password."
        if _is_json_req():
            return jsonify({"error": msg}), 401
        return render_template("login.html", error=msg, email=email, next=_safe_next()), 401
    if not user.get("active", True):
        msg = "This account has been deactivated. Contact your administrator."
        if _is_json_req():
            return jsonify({"error": msg}), 403
        return render_template("login.html", error=msg, email=email, next=_safe_next()), 403
    login_user(user)
    users.touch_login(user["id"])
    get_history().ensure_workspace(user["id"])
    dest = "/admin" if user.get("is_admin") else _safe_next()
    if _is_json_req():
        return jsonify({"ok": True, "redirect": dest})
    return redirect(dest)


@auth_bp.get("/signup")
def signup_page():
    if current_user():
        return redirect("/")
    return render_template("signup.html", free_limit=get_settings().auth.free_doc_limit)


@auth_bp.post("/signup")
def signup_submit():
    limited = _rate_limited("signup", *_SIGNUP_LIMIT)
    if limited:
        return limited
    data = request.get_json(silent=True) if request.is_json else request.form
    email = (data.get("email") or "").strip().lower()
    name = (data.get("name") or "").strip()
    phone = (data.get("phone") or "").strip()
    password = data.get("password") or ""
    users = get_users()
    if not phone:
        msg = "Please enter your phone number."
        if _is_json_req():
            return jsonify({"error": msg}), 400
        return render_template(
            "signup.html", error=msg, email=email, name=name, phone=phone,
            free_limit=get_settings().auth.free_doc_limit,
        ), 400
    try:
        user = users.create_user(email=email, name=name, password=password, phone=phone)
    except ValueError as e:
        if _is_json_req():
            return jsonify({"error": str(e)}), 400
        return render_template(
            "signup.html", error=str(e), email=email, name=name, phone=phone,
            free_limit=get_settings().auth.free_doc_limit,
        ), 400
    login_user(user)
    users.touch_login(user["id"])
    get_history().ensure_workspace(user["id"])
    if _is_json_req():
        return jsonify({"ok": True, "redirect": "/"})
    return redirect("/")


@auth_bp.post("/logout")
@auth_bp.get("/logout")
def logout():
    logout_user()
    return redirect(url_for("auth.login_page"))


# =========================================================== Google OAuth

@auth_bp.get("/auth/google")
def google_login():
    s = get_settings().auth
    if not s.oauth_enabled:
        return ("Google sign-in is not configured.", 503)
    state = secrets.token_urlsafe(24)
    session["oauth_state"] = state
    session["oauth_next"] = _safe_next()
    params = {
        "client_id": s.google_client_id,
        "redirect_uri": url_for("auth.google_callback", _external=True),
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "access_type": "online",
        "prompt": "select_account",
    }
    return redirect(GOOGLE_AUTH_URL + "?" + urlencode(params))


@auth_bp.get("/auth/google/callback")
def google_callback():
    s = get_settings().auth
    if not s.oauth_enabled:
        return redirect(url_for("auth.login_page"))
    if request.args.get("error"):
        return render_template("login.html", error="Google sign-in was cancelled.", next="/"), 400
    state = request.args.get("state")
    if not state or state != session.pop("oauth_state", None):
        return render_template("login.html", error="Sign-in security check failed. Please try again.", next="/"), 400
    code = request.args.get("code")
    if not code:
        return redirect(url_for("auth.login_page"))
    try:
        tok = requests.post(GOOGLE_TOKEN_URL, data={
            "code": code,
            "client_id": s.google_client_id,
            "client_secret": s.google_client_secret,
            "redirect_uri": url_for("auth.google_callback", _external=True),
            "grant_type": "authorization_code",
        }, timeout=15).json()
        access = tok.get("access_token")
        if not access:
            raise ValueError(f"no access token: {tok.get('error_description') or tok}")
        info = requests.get(
            GOOGLE_USERINFO_URL, headers={"Authorization": f"Bearer {access}"}, timeout=15,
        ).json()
        email = info.get("email")
        name = info.get("name") or (email or "").split("@")[0]
        if not email:
            raise ValueError("Google did not return an email")
    except Exception as e:
        logger.exception("Google OAuth failed: %s", e)
        return render_template("login.html", error="Google sign-in failed. Try again or use email.", next="/"), 400

    users = get_users()
    user = users.get_or_create_oauth_user(email, name, provider="google")
    if not user.get("active", True):
        return render_template("login.html", error="This account has been deactivated.", next="/"), 403
    login_user(user)
    users.touch_login(user["id"])
    get_history().ensure_workspace(user["id"])
    nxt = session.pop("oauth_next", "/")
    nxt = nxt if nxt.startswith("/") else "/"
    if user.get("is_admin"):
        return redirect("/admin")
    # Google never returns a phone number — collect it on first sign-in.
    if not user.get("phone"):
        return redirect("/complete-profile?next=" + nxt)
    return redirect(nxt)


# ====================================================== complete profile (phone)

@auth_bp.get("/complete-profile")
def complete_profile_page():
    u = current_user()
    if not u:
        return redirect(url_for("auth.login_page"))
    if u.get("phone") or u.get("is_admin"):
        return redirect(_safe_next())
    return render_template("complete_profile.html", me=u, next=_safe_next())


@auth_bp.post("/complete-profile")
def complete_profile_submit():
    u = current_user()
    if not u:
        return redirect(url_for("auth.login_page"))
    phone = (request.form.get("phone") or "").strip()
    if not phone:
        return render_template(
            "complete_profile.html", me=u, next=_safe_next(),
            error="Please enter your phone number.",
        ), 400
    try:
        get_users().set_phone(u["id"], phone)
    except ValueError as e:
        return render_template(
            "complete_profile.html", me=u, next=_safe_next(), error=str(e),
        ), 400
    return redirect(_safe_next())


# ======================================================= password reset

def _reset_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_settings().auth.secret_key, salt="pw-reset")


@auth_bp.get("/forgot")
def forgot_page():
    if current_user():
        return redirect("/")
    return render_template("forgot.html", email_enabled=get_settings().auth.email_enabled)


@auth_bp.post("/forgot")
def forgot_submit():
    limited = _rate_limited("forgot", 5, 900)   # 5 attempts / 15 min per IP
    if limited:
        return limited
    s = get_settings().auth
    email = (request.form.get("email") or "").strip().lower()
    if s.email_enabled and email:
        user = get_users().get_by_email(email)
        # Only password accounts can reset (Google users sign in with Google).
        if user and user.get("active", True) and user.get("auth_provider", "password") == "password":
            token = _reset_serializer().dumps(email)
            link = url_for("auth.reset_page", token=token, _external=True)
            html = (
                f'<div style="font-family:sans-serif;max-width:480px;margin:auto">'
                f'<h2 style="color:#6f42c1">Reset your password</h2>'
                f'<p>We received a request to reset your Catalyst LegalAI password. '
                f'This link is valid for 1 hour.</p>'
                f'<p><a href="{link}" style="background:#6f42c1;color:#fff;padding:10px 18px;'
                f'border-radius:10px;text-decoration:none;display:inline-block">Reset password</a></p>'
                f'<p style="color:#888;font-size:13px">If you didn\'t request this, you can ignore this email.</p>'
                f'</div>'
            )
            send_email(email, "Reset your Catalyst LegalAI password", html)
    # Always identical response — don't reveal whether the account exists.
    return render_template("forgot.html", sent=True, email_enabled=s.email_enabled)


@auth_bp.get("/reset/<token>")
def reset_page(token: str):
    try:
        email = _reset_serializer().loads(token, max_age=3600)
    except Exception:
        return render_template("reset.html", invalid=True), 400
    return render_template("reset.html", token=token, email=email)


@auth_bp.post("/reset/<token>")
def reset_submit(token: str):
    try:
        email = _reset_serializer().loads(token, max_age=3600)
    except Exception:
        return render_template("reset.html", invalid=True), 400
    pw = request.form.get("password") or ""
    users = get_users()
    user = users.get_by_email(email)
    if not user:
        return render_template("reset.html", invalid=True), 400
    try:
        users.set_password(user["id"], pw)
    except ValueError as e:
        return render_template("reset.html", token=token, email=email, error=str(e)), 400
    return redirect(url_for("auth.login_page"))
