"""
Contract Intelligence — the three comparison modes on one page.

  - version  : Version Review        (old vs new of the same document)
  - compare  : Comparative Analysis  (any two documents)
  - validate : Change Validation     (did B implement the requested changes?)

The two documents are uploaded through the normal /api/upload pipeline (so the
existing analysis + quota logic is reused — each uploaded doc counts as 1
credit). This endpoint just runs the comparison/validation on the two ready
doc_ids the page collected.
"""
from __future__ import annotations

import logging

from flask import Blueprint, jsonify, redirect, render_template, request, url_for

from ..analysis.service import DocumentService
from ..auth import current_user
from ..core.usage import set_usage_kind, set_usage_user
from ..storage.artifacts import get_artifacts
from ..storage.history import get_history

logger = logging.getLogger(__name__)
intel_bp = Blueprint("intel", __name__)

_MODE_TITLES = {
    "version": "Version Review",
    "compare": "Comparative Analysis",
    "validate": "Change Validation",
}
_MODE_SEP = {"version": "→", "compare": "vs", "validate": "→"}

_svc: DocumentService | None = None


def _service() -> DocumentService:
    global _svc
    if _svc is None:
        _svc = DocumentService()
    return _svc


@intel_bp.before_request
def _require_login():
    u = current_user()
    if u:
        set_usage_user(u["id"])
        return None
    if request.path.startswith("/api/"):
        return jsonify({"error": "Authentication required"}), 401
    return redirect(url_for("auth.login_page", next=request.path))


@intel_bp.get("/contract-intelligence")
def page():
    return render_template("contract_intelligence.html")


@intel_bp.post("/api/intel/run")
def run():
    data = request.get_json(silent=True) or {}
    mode = (data.get("mode") or "compare").strip()
    a_id = (data.get("doc_a_id") or "").strip()
    b_id = (data.get("doc_b_id") or "").strip()
    notes = (data.get("change_notes") or "").strip()
    force = bool(data.get("force"))

    if not a_id or not b_id:
        return jsonify({"error": "Two documents are required."}), 400
    if mode not in ("version", "compare", "validate"):
        return jsonify({"error": f"Unknown mode {mode!r}."}), 400

    # Ownership: both documents must belong to the current user.
    h = get_history()
    uid = current_user()["id"]
    if h.owner_of_doc(a_id) != uid or h.owner_of_doc(b_id) != uid:
        return jsonify({"error": "Document not found."}), 404

    # ---- Wallet gate ------------------------------------------------------
    from ..auth import get_users
    from ..core.tokens import cost as token_cost
    from ..storage.wallet import charge_user, sufficient
    user = current_user()
    cmp_cost = token_cost("compare")
    if not sufficient(user, cmp_cost):
        return jsonify({
            "error": "insufficient_tokens",
            "message": f"This needs {cmp_cost} tokens; you have {get_users().balance(user)}. Please add credits.",
            "required": cmp_cost, "available": get_users().balance(user),
        }), 402

    set_usage_kind("validate" if mode == "validate" else "compare")
    svc = _service()
    if mode == "validate":
        result, err = svc.validate_changes(a_id, b_id, change_notes=notes, force=force)
        if err:
            return jsonify({"error": err}), 400
        payload = result.model_dump(mode="json")
    else:
        # version / compare both use the structural comparison engine
        cmp, err = svc.compare(a_id, b_id, force=force)
        if err:
            return jsonify({"error": err}), 400
        payload = cmp.model_dump(mode="json")

    aid = _save_history(uid, mode, a_id, b_id, notes, payload)
    bal = charge_user(user, cmp_cost, "compare", _MODE_TITLES.get(mode, "Comparison"))
    return jsonify({"mode": mode, "result": payload, "history_id": aid,
                    "tokens_used": cmp_cost, "balance": bal})


def _save_history(uid, mode, a_id, b_id, notes, payload):
    """Persist a comparison run so the user can re-open it later."""
    try:
        h = get_history()
        a = h.get(a_id) or {}
        b = h.get(b_id) or {}
        a_name = a.get("original_filename") or "Document A"
        b_name = b.get("original_filename") or "Document B"
        subtitle = f"{a_name} {_MODE_SEP.get(mode, 'vs')} {b_name}"
        return get_artifacts().add(
            uid, "compare", _MODE_TITLES.get(mode, "Comparison"), subtitle,
            {"mode": mode, "doc_a_id": a_id, "doc_b_id": b_id,
             "doc_a_name": a_name, "doc_b_name": b_name,
             "change_notes": notes, "result": payload},
        )
    except Exception:
        logger.exception("Failed to save comparison history")
        return None


@intel_bp.get("/api/intel/history")
def history_list():
    uid = current_user()["id"]
    return jsonify({"items": get_artifacts().list(uid, kind="compare", limit=50)})


@intel_bp.get("/api/intel/history/<aid>")
def history_get(aid: str):
    store = get_artifacts()
    if store.owner_of(aid) != current_user()["id"]:
        return jsonify({"error": "Not found"}), 404
    row = store.get(aid)
    if not row or row.get("kind") != "compare":
        return jsonify({"error": "Not found"}), 404
    return jsonify(row)


@intel_bp.delete("/api/intel/history/<aid>")
def history_delete(aid: str):
    ok = get_artifacts().delete(aid, current_user()["id"])
    return (jsonify({"deleted": aid}) if ok else (jsonify({"error": "Not found"}), 404))
