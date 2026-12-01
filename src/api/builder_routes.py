"""
AI Document Builder routes.

  GET  /ai-document-builder         the 4-step wizard page
  GET  /api/builder/catalog         document-type catalog (categories + types)
  POST /api/builder/questions       { doc_type } -> dynamic questionnaire
  POST /api/builder/generate        { doc_type, answers, language } -> draft
                                     (consumes 1 credit)
  POST /api/builder/download        { title, body, doc_type, language, format }
                                     -> PDF or DOCX file
"""
from __future__ import annotations

import io
import logging
import re

from flask import (
    Blueprint, jsonify, redirect, render_template, request, send_file, url_for,
)

from ..auth import current_user, get_users
from ..core.usage import set_usage_kind, set_usage_user
from ..generation.builder import get_builder
from ..generation.catalog import CATALOG
from ..generation.export import to_docx, to_pdf
from ..generation.schema import GeneratedDocument
from ..storage.artifacts import get_artifacts

logger = logging.getLogger(__name__)
builder_bp = Blueprint("builder", __name__)


@builder_bp.before_request
def _require_login():
    u = current_user()
    if u:
        set_usage_user(u["id"])
        return None
    if request.path.startswith("/api/"):
        return jsonify({"error": "Authentication required"}), 401
    return redirect(url_for("auth.login_page", next=request.path))


@builder_bp.get("/ai-document-builder")
def page():
    return render_template("document_builder.html", catalog=CATALOG)


@builder_bp.get("/api/builder/catalog")
def catalog():
    return jsonify({"catalog": CATALOG})


@builder_bp.post("/api/builder/questions")
def questions():
    data = request.get_json(silent=True) or {}
    doc_type = (data.get("doc_type") or "").strip()
    if not doc_type:
        return jsonify({"error": "doc_type is required"}), 400
    try:
        q = get_builder().questions(doc_type)
    except Exception as e:
        logger.exception("question generation failed")
        return jsonify({"error": str(e)}), 500
    return jsonify(q.model_dump(mode="json"))


@builder_bp.post("/api/builder/generate")
def generate():
    # Wallet: drafting a document costs tokens.
    from ..core.tokens import cost as token_cost
    from ..storage.wallet import charge_user, sufficient
    users = get_users()
    user = current_user()
    draft_cost = token_cost("draft")
    if not sufficient(user, draft_cost):
        return jsonify({
            "error": "insufficient_tokens",
            "message": f"This needs {draft_cost} tokens; you have {users.balance(user)}. Please add credits.",
            "required": draft_cost, "available": users.balance(user),
        }), 402

    data = request.get_json(silent=True) or {}
    doc_type = (data.get("doc_type") or "").strip()
    answers = data.get("answers") or {}
    language = (data.get("language") or "en").lower()
    if language not in ("en", "hi", "kn"):
        language = "en"
    if not doc_type or not isinstance(answers, dict):
        return jsonify({"error": "doc_type and answers are required"}), 400

    set_usage_kind("generate")
    try:
        doc = get_builder().generate(doc_type, answers, language=language)
    except Exception as e:
        logger.exception("document generation failed")
        return jsonify({"error": str(e)}), 500

    bal = charge_user(user, draft_cost, "draft", f"Draft: {doc_type}")
    out = doc.model_dump(mode="json")
    out["tokens_used"] = draft_cost
    out["balance"] = bal

    # Persist to the user's builder history so they can re-open / re-download it.
    try:
        aid = get_artifacts().add(
            user["id"], "builder", out.get("title") or doc_type, doc_type,
            {"doc_type": doc_type, "title": out.get("title"),
             "body": out.get("body"), "language": language},
        )
        out["history_id"] = aid
    except Exception:
        logger.exception("Failed to save builder history")
    return jsonify(out)


@builder_bp.get("/api/builder/history")
def history_list():
    uid = current_user()["id"]
    return jsonify({"items": get_artifacts().list(uid, kind="builder", limit=50)})


@builder_bp.get("/api/builder/history/<aid>")
def history_get(aid: str):
    store = get_artifacts()
    if store.owner_of(aid) != current_user()["id"]:
        return jsonify({"error": "Not found"}), 404
    row = store.get(aid)
    if not row or row.get("kind") != "builder":
        return jsonify({"error": "Not found"}), 404
    return jsonify(row)


@builder_bp.patch("/api/builder/history/<aid>")
def history_update(aid: str):
    """Sync the current (possibly edited) draft back to its saved copy."""
    store = get_artifacts()
    uid = current_user()["id"]
    row = store.get(aid)
    if not row or store.owner_of(aid) != uid or row.get("kind") != "builder":
        return jsonify({"error": "Not found"}), 404
    data = request.get_json(silent=True) or {}
    d = row.get("data") or {}
    if "title" in data:
        d["title"] = data["title"]
    if "body" in data:
        d["body"] = data["body"]
    store.update(aid, uid, title=(data.get("title") or row.get("title")), data=d)
    return jsonify({"ok": True})


@builder_bp.delete("/api/builder/history/<aid>")
def history_delete(aid: str):
    ok = get_artifacts().delete(aid, current_user()["id"])
    return (jsonify({"deleted": aid}) if ok else (jsonify({"error": "Not found"}), 404))


_SAFE = re.compile(r"[^A-Za-z0-9 _-]+")


@builder_bp.post("/api/builder/download")
def download():
    data = request.get_json(silent=True) or {}
    fmt = (data.get("format") or "pdf").lower()
    doc = GeneratedDocument(
        doc_type=(data.get("doc_type") or "Document"),
        title=(data.get("title") or data.get("doc_type") or "Document"),
        body=(data.get("body") or ""),
        language=(data.get("language") or "en").lower(),
    )
    stem = _SAFE.sub("", doc.title).strip() or "document"

    if fmt == "docx":
        blob = to_docx(doc)
        return send_file(
            io.BytesIO(blob),
            mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            as_attachment=True, download_name=f"{stem}.docx",
        )
    blob = to_pdf(doc)
    return send_file(
        io.BytesIO(blob), mimetype="application/pdf",
        as_attachment=True, download_name=f"{stem}.pdf",
    )
