"""
Catalyst Legal AI - Flask entry point.

Run with: python app.py
Open:     http://127.0.0.1:5000
"""
from __future__ import annotations

import logging
from datetime import timedelta

from flask import Flask
from werkzeug.middleware.proxy_fix import ProxyFix

from src.api.admin_routes import admin_bp
from src.api.auth_routes import auth_bp
from src.api.builder_routes import builder_bp
from src.api.contract_intel_routes import intel_bp
from src.api.pages_routes import pages_bp
from src.api.routes import bp as api_bp
from src.api.analyst_routes import analyst_bp
from src.api.clone_routes import clone_bp
from src.api.creative_routes import creative_bp
from src.api.vault_routes import vault_bp
from src.api.voice_routes import voice_bp
from src.auth import current_user, get_users
from src.config import get_settings
from src.config.settings import configure_logging

configure_logging()
logger = logging.getLogger(__name__)
settings = get_settings()


def create_app() -> Flask:
    app = Flask(
        __name__,
        template_folder="web/templates",
        static_folder="web/static",
    )
    app.config["MAX_CONTENT_LENGTH"] = settings.ingestion.max_file_mb * 1024 * 1024
    app.config["SECRET_KEY"] = settings.auth.secret_key
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=settings.auth.session_days)
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = settings.auth.cookie_secure

    # Behind a reverse proxy (Caddy/nginx), trust the forwarded scheme/host/IP
    # so request.is_secure, redirects, and per-IP rate limiting work correctly.
    if settings.web.behind_proxy:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
        app.config["PREFERRED_URL_SCHEME"] = "https"

    # Initialise the user store (seeds the bootstrap admin on first run).
    get_users()

    app.register_blueprint(auth_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(pages_bp)
    app.register_blueprint(intel_bp)
    app.register_blueprint(builder_bp)
    app.register_blueprint(voice_bp)
    app.register_blueprint(analyst_bp)
    app.register_blueprint(clone_bp)
    app.register_blueprint(creative_bp)
    app.register_blueprint(vault_bp)
    app.register_blueprint(api_bp)

    @app.before_request
    def _require_phone():
        # Ensure every signed-in member has a callable phone number on file.
        # Google sign-in and legacy accounts may lack one — collect it once.
        from flask import redirect, request
        u = current_user()
        if not u or u.get("is_admin") or u.get("phone"):
            return None
        allowed = {
            "auth.complete_profile_page", "auth.complete_profile_submit",
            "auth.logout", "static", "api.healthz",
        }
        if (request.endpoint or "") in allowed:
            return None
        # Only interrupt full page navigations — never API/JSON/upload calls.
        if request.method == "GET" and "text/html" in (request.headers.get("Accept") or ""):
            return redirect("/complete-profile?next=" + (request.path or "/"))
        return None

    @app.after_request
    def _security_headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return resp

    # Make the current user + support contact available to every template.
    @app.context_processor
    def _inject_user():
        from src.core.tokens import get_config
        u = current_user()
        rem = get_users().remaining(u) if u else None
        cfg = get_config()
        return {
            "me": u,
            "me_remaining": rem,
            "token_balance": get_users().balance(u) if u else 0,
            "token_unlimited": get_users().is_unlimited(u) if u else False,
            "token_costs": cfg["feature_costs"],
            "low_balance_threshold": cfg.get("low_balance_threshold", 15),
            "wa_number": settings.contact.whatsapp_number,
            "wa_message": settings.contact.whatsapp_message,
            "support_email": settings.contact.support_email,
            "company_name": settings.contact.company_name,
            "oauth_enabled": settings.auth.oauth_enabled,
            "email_enabled": settings.auth.email_enabled,
        }

    logger.info(
        "Catalyst Legal AI app created (host=%s port=%d debug=%s)",
        settings.web.host, settings.web.port, settings.web.debug,
    )
    return app


if __name__ == "__main__":
    app = create_app()
    app.run(
        host=settings.web.host,
        port=settings.web.port,
        debug=settings.web.debug,
    )
