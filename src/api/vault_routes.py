"""
Smart Document Vault — capture, classify, file, find, and get your files back.

Intake is deliberately two-level (brief §2). Everything that can be done on our
own server is done first and costs the customer nothing: hashing, duplicate
detection, page counting, and text extraction from any file that carries its own
text (PDF text layer, Word, PowerPoint, Excel, plain text). The AI is called
only for pixels that have no text layer, and once per document to name and file
it. A 40-page text PDF used to cost 240 tokens; it now costs 3.

Uploads return immediately with a batch id and are processed ONE FILE AT A TIME
in a worker thread, each file becoming its own record. The browser polls for
per-file status, so a big mixed batch can no longer hit the gunicorn timeout.

  GET    /vault                        the vault page
  GET    /api/vault/limits             upload limits + what is used so far
  POST   /api/vault/add                start a batch          -> 202 batch_id
  GET    /api/vault/status/<bid>       live per-file progress
  POST   /api/vault/resolve/<bid>/<i>  already-indexed decision
  GET    /api/vault/search             q / folder / type / client / archived
  GET    /api/vault/facets             counts for the Type and Client views
  GET    /api/vault/folders            folder tree      (POST/PATCH/DELETE too)
  GET    /api/vault/expiring           upcoming renewals
  GET    /api/vault/<id>               one record, with full metadata
  PATCH  /api/vault/<id>               edit metadata / rename / move
  POST   /api/vault/<id>/approve       confirm the suggested name + folder
  POST   /api/vault/<id>/archive       archive / restore
  POST   /api/vault/<id>/retry         re-run AI filing after a failure
  DELETE /api/vault/<id>
  GET    /api/vault/file/<id>          view in the browser
  GET    /api/vault/original/<id>      download the original bytes
  GET    /api/vault/text/<id>          download the extracted text
  GET    /api/vault/zip                download a folder as a ZIP
  GET    /api/vault/versions/<gid>     version history
  GET    /api/vault/audit              audit trail (all, or ?doc=<id>)
"""
from __future__ import annotations

import hashlib
import io
import logging
import shutil
import tempfile
import threading
import zipfile
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from flask import (
    Blueprint, has_request_context, jsonify, redirect, render_template, request,
    send_file, url_for,
)

from ..analysis import vault_ai
from ..auth import current_user, get_users
from ..config import get_settings
from ..core.clock import today as app_today
from ..core.tokens import cost as token_cost, vault_limits
from ..core.usage import set_usage_kind, set_usage_user
from ..core.vision import ocr_image_bytes
from ..storage import vault_extract as vx
from ..storage.vault import FOLDERS, clean_path, get_vault, similarity
from ..storage.vault_jobs import get_jobs
from ..storage.wallet import charge_user, sufficient

logger = logging.getLogger(__name__)
vault_bp = Blueprint("vault", __name__)


@vault_bp.before_request
def _require_login():
    u = current_user()
    if u:
        set_usage_user(u["id"])
        return None
    if request.path.startswith("/api/"):
        return jsonify({"error": "Authentication required"}), 401
    return redirect(url_for("auth.login_page", next=request.path))


# ----------------------------------------------------------------- helpers

def _uid() -> str:
    return current_user()["id"]


def _ip() -> str:
    """Caller's IP, or "" when called from a worker thread (no request context)."""
    if not has_request_context():
        return ""
    return request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0].strip()


def _files_dir(uid: str) -> Path:
    d = Path(get_settings().storage.sqlite_db_path).parent / "vault_files" / uid
    d.mkdir(parents=True, exist_ok=True)
    return d


def _own(did: str) -> Optional[Dict[str, Any]]:
    """Document-level permission check. Returns the record only if it is the
    signed-in user's; every route goes through here (brief §15)."""
    v = get_vault()
    if v.owner_of(did) != _uid():
        return None
    return v.get(did)


def _deny(did: str = ""):
    get_vault().log(_uid(), "denied", did, f"{request.method} {request.path}", _ip())
    return jsonify({"error": "Not found"}), 404


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def _month_start() -> str:
    t = app_today()
    return f"{t.year:04d}-{t.month:02d}-01T00:00:00"


def _day_start() -> str:
    return app_today().isoformat() + "T00:00:00"


def _usage(uid: str) -> Dict[str, Any]:
    v = get_vault()
    lim = vault_limits()
    day = v.counts_since(uid, _day_start())
    month = v.counts_since(uid, _month_start())
    used_mb = round(v.storage_used(uid) / (1024 * 1024), 1)
    return {
        "uploads_today": day["docs"], "ai_pages_today": day["ai_pages"],
        "uploads_this_month": month["docs"], "storage_mb": used_mb,
        "storage_pct": min(100, int(used_mb / max(1, lim["max_storage_mb"]) * 100)),
    }


def _limit_block(uid: str) -> Optional[str]:
    """A sentence naming the limit that has been reached, or None."""
    lim, u = vault_limits(), _usage(uid)
    if u["uploads_today"] >= lim["max_uploads_per_day"]:
        return (f"You have reached today's upload limit of "
                f"{_plural(lim['max_uploads_per_day'], 'document')}. "
                f"Please try again tomorrow.")
    if u["uploads_this_month"] >= lim["max_uploads_per_month"]:
        return (f"You have reached this month's upload limit of "
                f"{_plural(lim['max_uploads_per_month'], 'document')}.")
    if u["storage_mb"] >= lim["max_storage_mb"]:
        return (f"Your vault is full ({lim['max_storage_mb']} MB). "
                f"Delete or archive some documents to free up space.")
    return None


# -------------------------------------------------------------------- pages

@vault_bp.get("/vault")
def page():
    v = get_vault()
    v.seed_folders(_uid())
    return render_template("vault.html", folders=FOLDERS, limits=vault_limits(),
                           accepted=sorted(vx.SUPPORTED_EXT))


@vault_bp.get("/api/vault/limits")
def limits():
    lim = dict(vault_limits())
    lim["formats"] = sorted(vx.SUPPORTED_EXT)
    return jsonify({"limits": lim, "usage": _usage(_uid()),
                    "costs": {"index": token_cost("vault_index") or 3,
                              "ocr_per_page": token_cost("vault_ocr_per_page") or 4}})


# ------------------------------------------------------------------- intake

@vault_bp.post("/api/vault/add")
def add():
    """Validate against the limits, stash the files, and hand off to a worker."""
    uid = _uid()
    lim = vault_limits()

    blocked = _limit_block(uid)
    if blocked:
        return jsonify({"error": "limit_reached", "message": blocked}), 429

    files = [f for f in request.files.getlist("files") if f and f.filename]
    if not files:
        one = request.files.get("file")
        if one and one.filename:
            files = [one]
    if not files:
        return jsonify({"error": "Please choose the documents you want to file."}), 400

    if len(files) > lim["max_files_per_upload"]:
        return jsonify({
            "error": "limit_reached",
            "message": f"You can upload {lim['max_files_per_upload']} files at a time; "
                       f"you chose {len(files)}. Please split it into smaller batches.",
        }), 400

    # Everything selected must be a format we can actually read, checked before
    # anything is written to disk so a bad file cannot half-start a batch.
    for f in files:
        try:
            vx.check_supported(f.filename)
        except vx.UnsupportedFile as e:
            return jsonify({"error": "unsupported", "message": str(e)}), 400

    tmp_dir = Path(tempfile.mkdtemp(prefix="vault_batch_"))
    saved: List[Dict[str, Any]] = []
    total = 0
    try:
        for i, f in enumerate(files):
            dest = tmp_dir / f"{i}{Path(f.filename).suffix.lower()}"
            f.save(str(dest))
            size = dest.stat().st_size
            total += size
            if size > lim["max_file_mb"] * 1024 * 1024:
                raise ValueError(
                    f"“{f.filename}” is {round(size / 1048576, 1)} MB — the limit is "
                    f"{lim['max_file_mb']} MB per file.")
            if total > lim["max_batch_mb"] * 1024 * 1024:
                raise ValueError(
                    f"That batch is over the {lim['max_batch_mb']} MB total limit. "
                    f"Please upload fewer files at a time.")
            saved.append({"name": f.filename, "size": size, "path": str(dest)})
    except ValueError as e:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return jsonify({"error": "limit_reached", "message": str(e)}), 400
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        logger.exception("Vault: could not stash the upload")
        return jsonify({"error": "Could not read those files. Please try again."}), 400

    jobs = get_jobs()
    batch = jobs.new(uid, saved)
    for job, s in zip(batch.items, saved):
        job.tmp_path = s["path"]

    # "These photos are pages of ONE document" — the old merge behaviour, now
    # opt-in instead of being forced on every multi-file upload.
    combine = (request.form.get("combine") or "").lower() in ("1", "true", "yes")
    user = current_user()
    ip = _ip()

    def _worker():
        set_usage_user(uid)
        set_usage_kind("vault")
        try:
            if combine and len(batch.items) > 1:
                _process_combined(batch.id, uid, user, ip)
            else:
                for job in batch.items:
                    _process_one(batch.id, job.idx, uid, user, ip=ip)
        except Exception:
            logger.exception("Vault batch worker crashed")
        finally:
            jobs.finish(batch.id)
            jobs.gc()
            # Temp files stay until the batch is resolved; duplicates may still
            # be waiting on the user. They are cleared by the reaper below.
            _schedule_cleanup(tmp_dir)

    threading.Thread(target=_worker, daemon=True).start()
    get_vault().log(uid, "upload", "", f"{len(files)} file(s)", _ip())
    return jsonify(batch.as_dict()), 202


def _schedule_cleanup(tmp_dir: Path, delay: int = 1800) -> None:
    t = threading.Timer(delay, lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
    t.daemon = True
    t.start()


def _ocr(png: bytes, mime: str) -> str:
    text, ok = ocr_image_bytes(png, mime)
    return text if ok else ""


def _process_one(bid: str, idx: int, uid: str, user: Dict[str, Any],
                 *, force: bool = False, ip: str = "") -> None:
    """Take one file all the way from bytes to a filed record."""
    jobs, v = get_jobs(), get_vault()
    job = jobs.item(bid, idx)
    if not job:
        return
    lim = vault_limits()
    name, path = job.name, Path(job.tmp_path)
    try:
        data = path.read_bytes()
    except OSError:
        jobs.update(bid, idx, stage="error",
                    error="That file is no longer available — please upload it again.")
        return

    jobs.update(bid, idx, stage="processing", detail="Checking for an existing copy…")
    sha = hashlib.sha256(data).hexdigest()
    job.sha = sha

    # ---- Level 1: already indexed? Free, and it happens before any AI call.
    if not force:
        dup = v.find_duplicate(uid, sha)
        if dup:
            jobs.update(bid, idx, stage="duplicate", existing=dup, similarity=100,
                        detail="This document is already indexed.")
            return

    # ---- Level 1: how much of this will actually need the AI?
    try:
        pages, ai_pages = vx.probe(name, data, max_pages=lim["max_pages_per_doc"])
    except vx.UnsupportedFile as e:
        jobs.update(bid, idx, stage="error", error=str(e))
        return
    ai_pages = min(ai_pages, lim["max_ai_pages_per_doc"])

    usage = _usage(uid)
    room = max(0, lim["max_ai_pages_per_day"] - usage["ai_pages_today"])
    if ai_pages > room:
        jobs.update(bid, idx, stage="error",
                    error=f"This needs {ai_pages} AI page(s) but only {room} remain in "
                          f"today's allowance. It will work again tomorrow.")
        return

    cost = (token_cost("vault_index") or 3) + ai_pages * (token_cost("vault_ocr_per_page") or 4)
    if not sufficient(user, cost):
        jobs.update(bid, idx, stage="error",
                    error=f"“{name}” needs {cost} tokens; you have "
                          f"{get_users().balance(user)}. Please add credits.")
        return

    # ---- Read the text. Only pages with no text layer reach the vision model.
    def _on_page(n: int, total: int, needs_ai: bool) -> None:
        jobs.update(bid, idx, stage="ocr" if needs_ai else "processing",
                    detail=(f"Reading page {n} of {total}"
                            + (" with AI" if needs_ai else "")))

    jobs.update(bid, idx, stage="processing", detail="Extracting text…")
    try:
        ex = vx.extract(name, data, max_pages=lim["max_pages_per_doc"],
                        ocr_budget=lim["max_ai_pages_per_doc"],
                        ocr=_ocr, on_page=_on_page)
    except vx.UnsupportedFile as e:
        jobs.update(bid, idx, stage="error", error=str(e))
        return
    except Exception:
        logger.exception("Vault: extraction blew up on %s", name)
        jobs.update(bid, idx, stage="error",
                    error="Unable to process this document. You can retry, or "
                          "download the original and try a different format.")
        return

    # ---- Level 1: near-duplicate of something already filed? Still free.
    if not force and ex.text:
        near = v.find_similar(uid, ex.text)
        if near:
            jobs.update(bid, idx, stage="duplicate", existing=near,
                        similarity=near.get("similarity", 0),
                        detail="This may be a new version of a document you already have.")
            return

    _finish_one(bid, idx, uid, user, name=name, data=data, ex=ex, sha=sha,
                cost=cost, ai_pages=ex.ocr_pages, ip=ip)


def _finish_one(bid: str, idx: int, uid: str, user: Dict[str, Any], *, name: str,
                data: bytes, ex: vx.Extracted, sha: str, cost: int,
                ai_pages: int, ip: str = "") -> None:
    """Classify, store the original, write the record, charge the wallet."""
    jobs, v = get_jobs(), get_vault()
    job = jobs.item(bid, idx)
    if not job:
        return

    # ---- Level 2: the one AI call — name it, file it, pull the metadata.
    jobs.update(bid, idx, stage="ai", detail="Naming and filing…")
    folders = [f["path"] for f in v.folders(uid)]
    meta: Dict[str, Any] = {}
    if ex.text:
        meta = vault_ai.classify(ex.text, folders)
    if not meta.get("title"):
        # Never fail silently: index it locally with the best name we can work
        # out, and let the user correct it in the review step (brief §14).
        fallback = vault_ai.local_meta(name, ex.text, ex.kind)
        fallback.update({k: val for k, val in meta.items() if val})
        meta = fallback
        cost = token_cost("vault_index") or 3 if ex.text else 0
        cost += ai_pages * (token_cost("vault_ocr_per_page") or 4)

    jobs.update(bid, idx, stage="indexing", detail="Adding to the index…")
    ext = Path(name).suffix.lower()
    orig = _files_dir(uid) / f"{sha[:16]}{ext}"
    try:
        orig.write_bytes(data)
    except OSError:
        logger.exception("Vault: could not store the original of %s", name)
        jobs.update(bid, idx, stage="error",
                    error="Could not save that document. Please try again.")
        return

    # Photographs also get a viewable PDF; everything else is viewed as-is.
    view_path = ""
    if ex.page_images:
        try:
            pdf = vault_ai.images_to_pdf([vault_ai.enhance_image(b) for b in ex.page_images])
            p = _files_dir(uid) / f"{sha[:16]}_view.pdf"
            p.write_bytes(pdf)
            view_path = str(p)
        except Exception:
            logger.exception("Vault: preview PDF failed for %s", name)

    rec = v.add(
        uid, meta, orig_path=str(orig), orig_name=name, sha256=sha, body=ex.text,
        pages=ex.pages, mime=vx.mime_for(name), size_bytes=len(data), ext=ext,
        text_source=ex.source, ocr_pages=ai_pages, file_path=view_path,
        status="review", uploaded_by=(user.get("name") or user.get("email") or ""),
        tokens_used=cost, group_id=job.group_id or None,
        change_note=("New version" if job.group_id else ""),
    )

    bal = None
    if cost:
        bal = charge_user(user, cost, "vault", f"Vault: {rec['title']}")
    v.log(uid, "upload", rec["id"], f"{name} → {rec['folder']}", ip)
    if ai_pages:
        v.log(uid, "ai", rec["id"], f"AI read {ai_pages} page(s) + filing", ip)

    # "Replace" — the new file supersedes the old record.
    if job.replaces:
        old = v.get(job.replaces)
        if old and old.get("user_id") == uid:
            v.delete(job.replaces, uid)
            v.log(uid, "delete", job.replaces, f"Replaced by {rec['id']}", ip)

    rec["suggested_filename"] = vault_ai.safe_filename(rec["title"], ext)
    rec["balance"] = bal
    jobs.update(bid, idx, stage="review", doc=rec, tokens_used=cost,
                ai_used=bool(ai_pages or ex.text),
                detail=("Read locally — no AI charge for the text"
                        if not ai_pages else f"{ai_pages} page(s) read by AI"))


def _process_combined(bid: str, uid: str, user: Dict[str, Any], ip: str = "") -> None:
    """Several photos that are pages of ONE document — the old merge behaviour,
    kept because photographing a multi-page agreement is a real workflow."""
    jobs, v = get_jobs(), get_vault()
    batch = jobs.get(bid)
    if not batch:
        return
    lim = vault_limits()
    blobs: List[bytes] = []
    for job in batch.items:
        try:
            blobs.append(Path(job.tmp_path).read_bytes())
        except OSError:
            blobs.append(b"")
    sha = hashlib.sha256(b"".join(blobs)).hexdigest()
    first = batch.items[0]

    for job in batch.items[1:]:
        jobs.update(bid, job.idx, stage="skipped",
                    detail=f"Filed as part of “{first.name}”")

    dup = v.find_duplicate(uid, sha)
    if dup:
        jobs.update(bid, 0, stage="duplicate", existing=dup, similarity=100,
                    detail="This document is already indexed.")
        return

    ai_pages = min(len(blobs), lim["max_ai_pages_per_doc"])
    cost = (token_cost("vault_index") or 3) + ai_pages * (token_cost("vault_ocr_per_page") or 4)
    if not sufficient(user, cost):
        jobs.update(bid, 0, stage="error",
                    error=f"This needs {cost} tokens; you have {get_users().balance(user)}.")
        return

    texts: List[str] = []
    for i, b in enumerate(blobs[:ai_pages], 1):
        jobs.update(bid, 0, stage="ocr", detail=f"Reading page {i} of {ai_pages} with AI")
        try:
            texts.append(_ocr(b, vx.mime_for(batch.items[i - 1].name)))
        except Exception:
            logger.exception("Vault: OCR failed on combined page %d", i)

    ex = vx.Extracted(text="\n\n".join(t for t in texts if t), pages=len(blobs),
                      ocr_pages=ai_pages, source="ocr", kind="image",
                      page_images=blobs)
    _finish_one(bid, 0, uid, user, name=first.name, data=b"".join(blobs), ex=ex,
                sha=sha, cost=cost, ai_pages=ai_pages, ip=ip)


@vault_bp.get("/api/vault/status/<bid>")
def status(bid: str):
    b = get_jobs().get(bid)
    if not b or b.user_id != _uid():
        return jsonify({"error": "Unknown upload"}), 404
    return jsonify(b.as_dict())


@vault_bp.post("/api/vault/resolve/<bid>/<int:idx>")
def resolve(bid: str, idx: int):
    """What to do about a document that is already indexed (brief §4):
    open the existing one, add as a new version, replace it, or cancel."""
    jobs = get_jobs()
    b = jobs.get(bid)
    if not b or b.user_id != _uid():
        return jsonify({"error": "Unknown upload"}), 404
    job = jobs.item(bid, idx)
    if not job or job.stage != "duplicate":
        return jsonify({"error": "Nothing to decide on"}), 400

    action = (request.get_json(silent=True) or {}).get("action", "skip")
    if action in ("cancel", "skip", "open"):
        jobs.update(bid, idx, stage="skipped", detail="Not filed again.")
        return jsonify({"ok": True, "stage": "skipped"})

    if action not in ("version", "replace"):
        return jsonify({"error": "Unknown action"}), 400

    existing = job.existing or {}
    job.group_id = existing.get("group_id", "")
    job.replaces = existing.get("id", "") if action == "replace" else ""
    uid, user, ip = _uid(), current_user(), _ip()

    def _worker():
        set_usage_user(uid)
        set_usage_kind("vault")
        try:
            _process_one(bid, idx, uid, user, force=True, ip=ip)
        except Exception:
            logger.exception("Vault: resolving a duplicate failed")
            jobs.update(bid, idx, stage="error", error="Could not file that document.")

    threading.Thread(target=_worker, daemon=True).start()
    return jsonify({"ok": True, "stage": "processing"})


# ------------------------------------------------------------------- search

@vault_bp.get("/api/vault/search")
def search():
    uid = _uid()
    v = get_vault()
    args = request.args
    items = v.search(
        uid,
        q=(args.get("q") or "").strip(),
        folder=(args.get("folder") or "").strip(),
        doc_type=(args.get("type") or "").strip(),
        client=(args.get("client") or "").strip(),
        status=(args.get("status") or "").strip(),
        archived=(args.get("archived") or "") in ("1", "true"),
    )
    return jsonify({"items": items, "folders": v.folder_counts(uid)})


@vault_bp.get("/api/vault/facets")
def facets():
    return jsonify(get_vault().facets(_uid()))


@vault_bp.get("/api/vault/expiring")
def expiring():
    return jsonify({"items": get_vault().expiring(_uid())})


# ------------------------------------------------------------------ folders

@vault_bp.get("/api/vault/folders")
def folders():
    return jsonify({"items": get_vault().folders(_uid())})


@vault_bp.post("/api/vault/folders")
def folder_create():
    path = clean_path((request.get_json(silent=True) or {}).get("path", ""))
    if not path:
        return jsonify({"error": "Please give the folder a name."}), 400
    get_vault().ensure_folder(_uid(), path, source="user")
    get_vault().log(_uid(), "folder", "", f"Created {path}", _ip())
    return jsonify({"ok": True, "path": path, "items": get_vault().folders(_uid())})


@vault_bp.patch("/api/vault/folders")
def folder_rename():
    d = request.get_json(silent=True) or {}
    old, new = clean_path(d.get("path", "")), clean_path(d.get("new_path", ""))
    if not old or not new:
        return jsonify({"error": "Both the old and new names are needed."}), 400
    moved = get_vault().rename_folder(_uid(), old, new)
    get_vault().log(_uid(), "rename", "", f"Folder {old} → {new} ({moved} docs)", _ip())
    return jsonify({"ok": True, "moved": moved, "items": get_vault().folders(_uid())})


@vault_bp.delete("/api/vault/folders")
def folder_delete():
    d = request.get_json(silent=True) or {}
    path = clean_path(d.get("path", ""))
    move_to = clean_path(d.get("move_to", "") or "Other")
    if not path:
        return jsonify({"error": "Which folder?"}), 400
    moved = get_vault().delete_folder(_uid(), path, move_to)
    get_vault().log(_uid(), "folder", "", f"Deleted {path}, {moved} docs → {move_to}", _ip())
    return jsonify({"ok": True, "moved": moved, "items": get_vault().folders(_uid())})


# ---------------------------------------------------------------- documents

@vault_bp.get("/api/vault/<did>")
def detail(did: str):
    rec = _own(did)
    if not rec:
        return _deny(did)
    rec["versions"] = get_vault().versions(rec["group_id"])
    rec["audit"] = get_vault().audit(_uid(), did, limit=50)
    return jsonify(rec)


@vault_bp.patch("/api/vault/<did>")
def update(did: str):
    rec = _own(did)
    if not rec:
        return _deny(did)
    data = request.get_json(silent=True) or {}
    v = get_vault()
    ok = v.update(did, _uid(), **data)
    if ok:
        renamed = data.get("title") and data["title"] != rec["title"]
        moved = data.get("folder") and clean_path(data["folder"]) != rec["folder"]
        v.log(_uid(), "rename" if renamed else "edit", did,
              (f"→ {data.get('title')}" if renamed else "") +
              (f" moved to {clean_path(data['folder'])}" if moved else ""), _ip())
    return jsonify({"ok": ok, "doc": v.get(did)})


@vault_bp.post("/api/vault/<did>/approve")
def approve(did: str):
    """The user has checked the suggested name and folder (brief §1)."""
    rec = _own(did)
    if not rec:
        return _deny(did)
    v = get_vault()
    data = request.get_json(silent=True) or {}
    if data:
        v.update(did, _uid(), **data)
    v.set_status(did, "indexed")
    v.log(_uid(), "edit", did, "Approved filing", _ip())
    return jsonify({"ok": True, "doc": v.get(did)})


@vault_bp.post("/api/vault/<did>/archive")
def archive(did: str):
    if not _own(did):
        return _deny(did)
    on = bool((request.get_json(silent=True) or {}).get("archived", True))
    ok = get_vault().set_archived(did, _uid(), on)
    get_vault().log(_uid(), "edit", did, "Archived" if on else "Restored", _ip())
    return jsonify({"ok": ok, "archived": on})


@vault_bp.post("/api/vault/<did>/retry")
def retry(did: str):
    """Re-run the AI filing on a document that was indexed locally after a
    failure — no re-upload, no second OCR charge."""
    rec = _own(did)
    if not rec:
        return _deny(did)
    v = get_vault()
    full = v.get(did, with_body=True) or {}
    body = full.get("body") or ""
    if not body:
        return jsonify({"error": "There is no text in this document to work from. "
                                 "Please edit the details by hand."}), 400
    user = current_user()
    price = token_cost("vault_index") or 3
    if not sufficient(user, price):
        return jsonify({"error": "insufficient_tokens", "required": price,
                        "available": get_users().balance(user),
                        "message": f"Retrying needs {price} tokens."}), 402
    set_usage_kind("vault")
    meta = vault_ai.classify(body, [f["path"] for f in v.folders(_uid())])
    if not meta.get("title"):
        return jsonify({"error": "The AI could not read this one. Please edit the "
                                 "details by hand."}), 502
    v.update(did, _uid(), **{k: val for k, val in meta.items()
                             if k in ("title", "folder", "doc_type", "tags", "parties",
                                      "client", "doc_number", "case_number", "amount",
                                      "address", "court", "issuer", "property_number",
                                      "issue_date", "expiry_date", "language")})
    v.set_status(did, "review")
    bal = charge_user(user, price, "vault", f"Vault retry: {meta.get('title')}")
    v.log(_uid(), "ai", did, "Retried AI filing", _ip())
    return jsonify({"ok": True, "doc": v.get(did), "balance": bal})


@vault_bp.delete("/api/vault/<did>")
def delete(did: str):
    rec = _own(did)
    if not rec:
        return _deny(did)
    ok = get_vault().delete(did, _uid())
    get_vault().log(_uid(), "delete", did, rec.get("title", ""), _ip())
    return jsonify({"deleted": did}) if ok else (jsonify({"error": "Not found"}), 404)


@vault_bp.get("/api/vault/versions/<gid>")
def versions(gid: str):
    uid = _uid()
    return jsonify({"items": [v for v in get_vault().versions(gid) if v["user_id"] == uid]})


@vault_bp.get("/api/vault/audit")
def audit():
    return jsonify({"items": get_vault().audit(
        _uid(), (request.args.get("doc") or "").strip())})


# ---------------------------------------------------------------- downloads

@vault_bp.get("/api/vault/file/<did>")
def file(did: str):
    """View in the browser — the tidied PDF for photos, the original otherwise."""
    rec = _own(did)
    if not rec:
        return _deny(did)
    p = Path(rec.get("file_path") or rec.get("orig_path") or "")
    if not p.exists():
        return jsonify({"error": "That file is missing from storage."}), 404
    get_vault().log(_uid(), "view", did, rec.get("title", ""), _ip())
    mime = "application/pdf" if p.suffix.lower() == ".pdf" else (rec.get("mime") or "")
    return send_file(str(p), mimetype=mime or None, as_attachment=False,
                     download_name=vault_ai.safe_filename(rec["title"], p.suffix))


@vault_bp.get("/api/vault/original/<did>")
def original(did: str):
    """The file exactly as it was uploaded (brief §12)."""
    rec = _own(did)
    if not rec:
        return _deny(did)
    # Records filed before originals were kept only have the rendered PDF —
    # hand that over rather than showing the user a dead button.
    p = Path(rec.get("orig_path") or "")
    if not p.exists():
        p = Path(rec.get("file_path") or "")
    if not p.exists():
        return jsonify({"error": "The original is not available for this record."}), 404
    name = rec.get("orig_name") if rec.get("orig_path") and p.name == Path(
        rec["orig_path"]).name else vault_ai.safe_filename(rec["title"], p.suffix)
    get_vault().log(_uid(), "download", did, name or "", _ip())
    return send_file(str(p), mimetype=rec.get("mime") or None, as_attachment=True,
                     download_name=name or vault_ai.safe_filename(rec["title"], p.suffix))


@vault_bp.get("/api/vault/text/<did>")
def text(did: str):
    rec = _own(did)
    if not rec:
        return _deny(did)
    full = get_vault().get(did, with_body=True) or {}
    body = full.get("body") or ""
    if not body:
        return jsonify({"error": "No text was extracted from this document."}), 404
    get_vault().log(_uid(), "download", did, "extracted text", _ip())
    return send_file(io.BytesIO(body.encode("utf-8")), mimetype="text/plain",
                     as_attachment=True,
                     download_name=vault_ai.safe_filename(rec["title"], ".txt"))


@vault_bp.get("/api/vault/zip")
def zip_folder():
    """Download a folder — originals, in their folder structure, plus an index."""
    uid = _uid()
    folder = clean_path(request.args.get("folder") or "")
    items = get_vault().search(uid, folder=folder, limit=500)
    if not items:
        return jsonify({"error": "There is nothing in that folder yet."}), 404
    buf = io.BytesIO()
    manifest = []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        seen: Dict[str, int] = {}
        for rec in items:
            p = Path(rec.get("orig_path") or "")
            if not p.exists():
                continue
            fname = vault_ai.safe_filename(rec["title"], p.suffix)
            arc = f"{rec['folder']}/{fname}"
            if arc in seen:
                seen[arc] += 1
                arc = f"{rec['folder']}/{Path(fname).stem} ({seen[arc]}){p.suffix}"
            else:
                seen[arc] = 1
            z.write(str(p), arc)
            manifest.append({k: rec.get(k) for k in (
                "title", "doc_type", "folder", "parties", "doc_number", "client",
                "issue_date", "expiry_date", "tags", "version", "orig_name",
                "created_at", "pages")})
        import json as _json
        z.writestr("vault-index.json", _json.dumps(manifest, indent=2, ensure_ascii=False))
    buf.seek(0)
    get_vault().log(uid, "download", "", f"ZIP of {folder or 'whole vault'}", _ip())
    name = (folder.replace("/", " - ") if folder else "Document Vault")
    return send_file(buf, mimetype="application/zip", as_attachment=True,
                     download_name=f"{name}.zip")
