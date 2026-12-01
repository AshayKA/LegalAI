"""
Data Analyst — ask questions about a spreadsheet in plain English.

  GET  /data-analyst              the page
  POST /api/analyst/upload        CSV/Excel/JSON -> dataset profile
  POST /api/analyst/ask           { dataset_id, question } -> answer + charts
  GET/DELETE /api/analyst/history saved analyses

Ported from the AgentHub Data Analyst agent. AgentHub's primary path used the
Azure AI Foundry Code Interpreter (real Python in a sandbox); that needs Azure
Foundry credentials this deployment doesn't have, so we use its second path —
profile the dataset locally with pandas, then reason over that profile with the
app's existing model. Charts are returned as a small JSON spec the page renders.
"""
from __future__ import annotations

import json
import logging
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List

from flask import (
    Blueprint, jsonify, redirect, render_template, request, url_for,
)

from ..analysis.dataprofile import SUPPORTED_DATA_EXT, profile_file
from ..auth import current_user, get_users
from ..config import get_settings
from ..core.llm import get_llm
from ..core.tokens import cost as token_cost
from ..core.usage import set_usage_kind, set_usage_user
from ..storage.artifacts import get_artifacts
from ..storage.wallet import charge_user, sufficient

logger = logging.getLogger(__name__)
analyst_bp = Blueprint("analyst", __name__)

MAX_DATA_MB = 20

ANALYST_SYSTEM = """You are a senior data analyst. You are given a profile of the \
user's uploaded dataset (schema, column types, sample rows and summary statistics) \
and a question about it.

RULES:
- Answer the question directly and specifically, using the real numbers from the profile.
- Lead with the answer, then the reasoning. Use short paragraphs and markdown tables
  for figures. Bold the key numbers.
- Write for a business owner, NOT a data scientist. Never use programming or
  statistics jargon: dtype, int64, float64, object, NaN, null, dataframe, index
  column, n_missing, pct_missing, n_unique, astype, coerce, schema. Say "blank"
  not "NaN", "different values" not "unique count", "text" not "object".
- Do NOT output a column-by-column profile table of types, blank counts and unique
  counts — that is internal working, not an answer. Describe a column only when the
  question is about it.
- Keep data-quality caveats to at most two short bullets at the end, in plain words,
  and only when they change the answer.
- Base every figure on the profile. If the profile is insufficient to answer exactly
  (for example it needs a row-by-row calculation not present in the statistics), say
  so plainly and give the best estimate you can, clearly labelled as an estimate.
- Never invent columns or values that are not in the dataset.
- When the FULL DATASET is provided, compute exact totals from it — do not describe
  your answer as an estimate or say the sample is incomplete.
- Do not add a currency symbol unless the data or column name specifies one; write
  plain numbers otherwise.
- Finish with a short "What this means" line of practical interpretation.

If a chart would help, ALSO emit ONE fenced block exactly like:
```chart
{"type":"bar","title":"Revenue by month","x_key":"month","series":["revenue"],
 "data":[{"month":"Jan","revenue":120}]}
```
Use type one of line|bar|pie|area. Keep data under 24 points. Only include a chart
when the data genuinely supports it."""

_CHART_RE = re.compile(r"```chart\s*(\{.*?\})\s*```", re.DOTALL)
# The sandbox emits links like [Download](sandbox:/mnt/data/x.png) that only work
# inside Azure's own UI — strip them; we render the images ourselves.
_SANDBOX_LINK_RE = re.compile(r"\[([^\]]*)\]\(sandbox:[^)]*\)")


def _strip_sandbox_links(text: str) -> str:
    text = _SANDBOX_LINK_RE.sub("", text or "")
    # Drop now-dangling lead-ins like "Download the chart (revenue by month):"
    text = re.sub(r"(?im)^[ \t]*[-*]?[ \t]*(?:you can )?download[^\n]*:?[ \t]*$", "", text)
    text = re.sub(r"(?im)^[ \t]*[-*]?[ \t]*\(?chart saved[^\n]*$", "", text)
    # tidy up leftover empty bullets and blank runs
    text = re.sub(r"\n[ \t]*[-*][ \t]*\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


_CHART_CLAIM_RE = re.compile(
    r"(?im)^[ \t]*[-*]?[ \t]*(?:i(?:'ve| have)?\s+)?"
    r"(?:also\s+)?(?:created|added|included|generated|produced|plotted|drawn|made|"
    r"attached|prepared)\b[^\n]*\b(?:chart|graph|plot|visuali[sz]ation)[^\n]*$")


def _drop_chart_claims(text: str) -> str:
    """Remove sentences claiming a chart when none was actually delivered.

    The agent decides for itself whether to draw one, and occasionally says it
    made a chart without emitting a file. Promising a picture the reader cannot
    see is the exact complaint this feature had, so the claim goes rather than
    the reader being left hunting for it.
    """
    if not text:
        return text
    out = _CHART_CLAIM_RE.sub("", text)
    # Same claim mid-paragraph rather than on its own line.
    out = re.sub(r"(?i)(?:^|(?<=[.!?])\s+)[^.!?\n]*\b(?:created|added|included|"
                 r"generated|plotted)\b[^.!?\n]*\b(?:chart|graph|plot)\b[^.!?\n]*[.!?]",
                 " ", out)
    out = re.sub(r"\n[ \t]*[-*][ \t]*\n", "\n", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    return re.sub(r"\n{3,}", "\n\n", out).strip()


def _extract_charts(text: str):
    """Pull ```chart blocks out of the reply; return (clean_text, charts)."""
    charts: List[Dict[str, Any]] = []
    for m in _CHART_RE.finditer(text or ""):
        try:
            spec = json.loads(m.group(1))
            if spec.get("type") in ("line", "bar", "pie", "area") and spec.get("data"):
                spec.setdefault("title", "Chart")
                charts.append(spec)
        except json.JSONDecodeError:
            continue
    return _CHART_RE.sub("", text or "").strip(), charts


@analyst_bp.before_request
def _require_login():
    u = current_user()
    if u:
        set_usage_user(u["id"])
        return None
    if request.path.startswith("/api/"):
        return jsonify({"error": "Authentication required"}), 401
    return redirect(url_for("auth.login_page", next=request.path))


@analyst_bp.get("/data-analyst")
def page():
    return render_template("analyst.html")


@analyst_bp.post("/api/analyst/upload")
def upload():
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"error": "Please choose a spreadsheet to analyse."}), 400
    ext = Path(f.filename).suffix.lower()
    if ext not in SUPPORTED_DATA_EXT:
        return jsonify({
            "error": "Unsupported file. Use CSV, Excel (.xlsx/.xls) or JSON."
        }), 400
    data = f.read()
    if not data:
        return jsonify({"error": "That file is empty."}), 400
    if len(data) > MAX_DATA_MB * 1024 * 1024:
        return jsonify({"error": f"File is too large (max {MAX_DATA_MB} MB)."}), 400

    # Keep the file on disk — the Code Interpreter needs the real file, not just
    # a profile — under a per-dataset name so it can be re-used for follow-ups.
    dataset_id = "d_" + uuid.uuid4().hex[:12]
    store_dir = _uploads_dir()
    stored = store_dir / f"{dataset_id}{Path(f.filename).suffix.lower()}"
    stored.write_bytes(data)

    try:
        prof = profile_file(stored, name=f.filename)
    except Exception as e:
        logger.exception("Dataset profiling failed")
        try:
            stored.unlink()
        except OSError:
            pass
        return jsonify({"error": f"Could not read that file: {e}"}), 400

    get_artifacts().add(
        current_user()["id"], "dataset", f.filename,
        f"{prof['rows']} rows × {len(prof['columns'])} columns",
        {"dataset_id": dataset_id, "stored_path": str(stored), **prof},
    )
    return jsonify({
        "dataset_id": dataset_id,
        "name": prof["name"],
        "rows": prof["rows"],
        "columns": prof["columns"],
        "preview_rows": prof["preview_rows"],
    })


def _uploads_dir() -> Path:
    d = Path(get_settings().storage.sqlite_db_path).parent / "analyst_uploads"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _artifacts_dir() -> Path:
    d = Path(get_settings().storage.sqlite_db_path).parent / "analyst_artifacts"
    d.mkdir(parents=True, exist_ok=True)
    return d


@analyst_bp.get("/api/analyst/datasets")
def datasets():
    """The user's own uploaded datasets, newest first — powers the rail."""
    uid = current_user()["id"]
    out = []
    for row in get_artifacts().list(uid, kind="dataset", limit=12):
        full = get_artifacts().get(row["id"]) or {}
        d = full.get("data") or {}
        if not d.get("dataset_id"):
            continue
        out.append({
            "dataset_id": d.get("dataset_id"),
            "name": d.get("name") or row.get("title") or "Dataset",
            "rows": d.get("rows") or 0,
            "columns": d.get("columns") or [],
            "preview_rows": (d.get("preview_rows") or [])[:5],
            "created_at": row.get("created_at"),
            "available": bool(d.get("stored_path")
                              and Path(d["stored_path"]).exists()),
        })
    return jsonify({"items": out})


def _dataset_for(dataset_id: str, uid: str) -> Dict[str, Any]:
    """Return the stored data blob for one of this user's datasets."""
    for row in get_artifacts().list(uid, kind="dataset", limit=50):
        full = get_artifacts().get(row["id"])
        if full and (full.get("data") or {}).get("dataset_id") == dataset_id:
            return full.get("data") or {}
    return {}


@analyst_bp.get("/api/analyst/chart/<name>")
def chart_image(name: str):
    """Serve a chart PNG produced by the sandbox."""
    from flask import send_file
    safe = Path(name).name           # no directory traversal
    p = _artifacts_dir() / safe
    if not p.exists():
        return jsonify({"error": "Not found"}), 404
    return send_file(str(p), mimetype="image/png")


@analyst_bp.post("/api/analyst/ask")
def ask():
    data = request.get_json(silent=True) or {}
    question = (data.get("question") or "").strip()
    dataset_id = (data.get("dataset_id") or "").strip()
    if not question:
        return jsonify({"error": "Please type a question."}), 400

    uid = current_user()["id"]
    ds = _dataset_for(dataset_id, uid) if dataset_id else {}
    profile = ds.get("profile_text", "")
    if dataset_id and not ds:
        return jsonify({"error": "That dataset is no longer available. Please upload it again."}), 404
    # Without a dataset there is nothing to reason over, and a model asked to
    # analyse an empty profile will invent plausible-looking columns and figures.
    # Refuse instead — a fabricated answer is far worse than no answer.
    if not ds or not (profile or ds.get("stored_path")):
        return jsonify({"error": "Please upload a spreadsheet first, then ask your "
                                 "question about it."}), 400

    cost = token_cost("analyst")
    user = current_user()
    if not sufficient(user, cost):
        return jsonify({
            "error": "insufficient_tokens",
            "message": f"This needs {cost} tokens; you have {get_users().balance(user)}. Please add credits.",
            "required": cost, "available": get_users().balance(user),
        }), 402

    set_usage_kind("analyst")

    # ---- Preferred: Foundry Code Interpreter (runs real Python on the file) --
    from ..analysis import foundry_analyst
    stored = ds.get("stored_path")
    if stored and Path(stored).exists() and foundry_analyst.is_configured():
        try:
            answer, images = foundry_analyst.analyse(
                Path(stored), question, _artifacts_dir())
            answer = _strip_sandbox_links(answer)
            if not images:
                answer = _drop_chart_claims(answer)
            bal = charge_user(user, cost, "analyst", f"Data analysis: {question[:60]}")
            return jsonify({
                "answer": answer, "charts": [],
                "images": [f"/api/analyst/chart/{n}" for n in images],
                "engine": "code_interpreter",
                "tokens_used": cost, "balance": bal,
            })
        except Exception:
            logger.exception("Code Interpreter failed — falling back to profile analysis")

    # ---- Fallback: reason over the locally computed profile ------------------
    prompt = (f"Dataset profile:\n{profile}\n\nQuestion: {question}"
              if profile else question)
    try:
        raw = get_llm().complete(
            [{"role": "system", "content": ANALYST_SYSTEM},
             {"role": "user", "content": prompt}],
            max_tokens=get_settings().llm.max_tokens, temperature=0.1,
        )
    except Exception:
        logger.exception("Data analysis failed")
        return jsonify({"error": "The analysis failed. Please try again."}), 500

    answer, charts = _extract_charts(raw)
    bal = charge_user(user, cost, "analyst", f"Data analysis: {question[:60]}")
    return jsonify({"answer": answer, "charts": charts, "images": [],
                    "engine": "profile", "tokens_used": cost, "balance": bal})


# ------------------------------------------------------------------ history

@analyst_bp.post("/api/analyst/history")
def history_save():
    data = request.get_json(silent=True) or {}
    title = (data.get("title") or "Analysis").strip()[:200]
    body = (data.get("body") or "").strip()
    if not body:
        return jsonify({"error": "Nothing to save."}), 400
    aid = get_artifacts().add(
        current_user()["id"], "analyst", title, data.get("subtitle") or "Data analysis",
        {"title": title, "body": body, "charts": data.get("charts") or []},
    )
    return jsonify({"id": aid})


@analyst_bp.get("/api/analyst/history")
def history_list():
    return jsonify({"items": get_artifacts().list(current_user()["id"], kind="analyst", limit=50)})


@analyst_bp.get("/api/analyst/history/<aid>")
def history_get(aid: str):
    store = get_artifacts()
    if store.owner_of(aid) != current_user()["id"]:
        return jsonify({"error": "Not found"}), 404
    row = store.get(aid)
    if not row or row.get("kind") != "analyst":
        return jsonify({"error": "Not found"}), 404
    return jsonify(row)


@analyst_bp.delete("/api/analyst/history/<aid>")
def history_delete(aid: str):
    ok = get_artifacts().delete(aid, current_user()["id"])
    return (jsonify({"deleted": aid}) if ok else (jsonify({"error": "Not found"}), 404))
