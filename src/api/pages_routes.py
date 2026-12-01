"""
Public informational pages: About, FAQ, Contact, Terms, Privacy.

These are static marketing/legal pages, reachable without logging in. They live
in their own blueprint so they're outside the app's login guard.
"""
from __future__ import annotations

from flask import Blueprint, render_template

pages_bp = Blueprint("pages", __name__)


@pages_bp.get("/about")
def about():
    return render_template("about.html")


@pages_bp.get("/faq")
def faq():
    return render_template("faq.html")


@pages_bp.get("/contact")
def contact():
    return render_template("contact.html")


@pages_bp.get("/terms")
def terms():
    return render_template("terms.html")


@pages_bp.get("/privacy")
def privacy():
    return render_template("privacy.html")
