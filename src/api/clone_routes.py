"""
Document Clone — turn a scan or photo into an editable document.

  GET  /document-clone            the page
  POST /api/clone/run             file (+ mode, target_lang) -> rebuilt document
  GET  /api/clone/download/<id>   docx | pdf | html
"""
from __future__ import annotations

import io
import re
import logging
import uuid
from pathlib import Path

from flask import (
    Blueprint, jsonify, redirect, render_template, request, send_file, url_for,
)

from ..auth import current_user, get_users
from ..config import get_settings
from ..core.tokens import cost as token_cost
from ..core.usage import set_usage_kind, set_usage_user
from ..generation import clone as cloner
from ..storage.artifacts import get_artifacts
from ..storage.wallet import charge_user, sufficient

logger = logging.getLogger(__name__)
clone_bp = Blueprint("clone", __name__)

SUPPORTED = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
MAX_MB = 25


@clone_bp.before_request
def _require_login():
    u = current_user()
    if u:
        set_usage_user(u["id"])
        return None
    if request.path.startswith("/api/"):
        return jsonify({"error": "Authentication required"}), 401
    return redirect(url_for("auth.login_page", next=request.path))


@clone_bp.get("/document-clone")
def page():
    return render_template("clone.html", languages=cloner.LANG_NAMES)


def _work_dir() -> Path:
    d = Path(get_settings().storage.sqlite_db_path).parent / "clone_out"
    d.mkdir(parents=True, exist_ok=True)
    return d


@clone_bp.post("/api/clone/run")
def run():
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"error": "Please choose a document to clone."}), 400
    ext = Path(f.filename).suffix.lower()
    if ext not in SUPPORTED:
        return jsonify({"error": "Unsupported file. Use PDF, JPG, PNG or TIFF."}), 400
    data = f.read()
    if not data:
        return jsonify({"error": "That file is empty."}), 400
    if len(data) > MAX_MB * 1024 * 1024:
        return jsonify({"error": f"File is too large (max {MAX_MB} MB)."}), 400

    mode = (request.form.get("mode") or "editable").strip()      # editable | translate | both
    target = (request.form.get("target_lang") or "en").lower()
    # "visual" keeps the design and swaps the text, so it translates too whenever
    # a target language other than the original is chosen.
    translate_to = target if mode in ("translate", "both", "visual") else None

    # Charged per page, like OCR — a clone reads every page.
    import tempfile
    tmpdir = Path(tempfile.mkdtemp(prefix="clone_"))
    src = tmpdir / Path(f.filename).name
    src.write_bytes(data)
    try:
        n_pages = len(cloner.page_images(src))
    except Exception:
        logger.exception("Could not read the document")
        return jsonify({"error": "Could not read that document."}), 400
    if not n_pages:
        return jsonify({"error": "No pages found in that document."}), 400

    per_page = token_cost("clone_per_page") or 15
    cost = per_page * n_pages
    user = current_user()
    if not sufficient(user, cost):
        return jsonify({
            "error": "insufficient_tokens",
            "message": f"This needs {cost} tokens ({n_pages} page(s)); you have {get_users().balance(user)}.",
            "required": cost, "available": get_users().balance(user),
        }), 402

    set_usage_kind("clone")

    # --- Visual mode: keep the original design, swap only the text -----------
    if mode == "visual":
        try:
            imgs, vstats = cloner.clone_visual(src, translate_to=translate_to)
        except Exception:
            logger.exception("Visual clone failed")
            return jsonify({"error": "Could not rebuild that page. Please try a clearer scan."}), 500
        finally:
            try:
                src.unlink(); tmpdir.rmdir()
            except OSError:
                pass
        if not imgs:
            return jsonify({"error": "We couldn't read that document."}), 422
        job = "c_" + uuid.uuid4().hex[:12]
        out = _work_dir()
        (out / f"{job}.pdf").write_bytes(cloner.pages_to_pdf(imgs))
        # Keep the redrawn pages themselves. The PDF alone cannot be re-exported
        # at a different size without a lossy round-trip, and print/Canva work
        # needs the real pixels.
        for i, png in enumerate(imgs, 1):
            (out / f"{job}_p{i}.png").write_bytes(png)
        import base64 as _b64
        previews = ["data:image/png;base64," + _b64.b64encode(i).decode() for i in imgs[:5]]
        title = Path(f.filename).stem
        get_artifacts().add(
            user["id"], "clone", title,
            f"{vstats['pages']} page(s) · design preserved",
            {"job": job, "title": title, "stats": vstats, "mode": "visual",
             "translated_to": translate_to or ""},
        )
        bal = charge_user(user, cost, "clone", f"Visual clone: {title} ({n_pages}p)")
        src_w = src_h = 0
        try:
            from PIL import Image as _I
            with _I.open(io.BytesIO(imgs[0])) as _im:
                src_w, src_h = _im.size
        except Exception:
            pass
        return jsonify({"job": job, "title": title, "visual": True,
                        "stats": {"pages": vstats["pages"], "images": 0, "tables": 0,
                                  "regions": vstats.get("regions", 0),
                                  "engine": vstats.get("engine", "")},
                        "source_size": {"w": src_w, "h": src_h},
                        "previews": previews, "tokens_used": cost, "balance": bal})

    try:
        pages, stats = cloner.clone_document(src, translate_to=translate_to)
    except Exception:
        logger.exception("Document clone failed")
        return jsonify({"error": "Could not rebuild that document. Please try a clearer scan."}), 500
    finally:
        try:
            src.unlink()
            tmpdir.rmdir()
        except OSError:
            pass

    if not pages:
        return jsonify({"error": "We couldn't read any content from that document."}), 422

    title = Path(f.filename).stem
    html = cloner.to_html(pages, title=title)
    job = "c_" + uuid.uuid4().hex[:12]
    out = _work_dir()
    (out / f"{job}.html").write_text(html, encoding="utf-8")
    try:
        (out / f"{job}.docx").write_bytes(cloner.to_docx(pages, title=title))
    except Exception:
        logger.exception("DOCX build failed")

    get_artifacts().add(
        user["id"], "clone", title,
        f"{stats['pages']} page(s) · {stats['images']} image(s) · {stats['tables']} table(s)",
        {"job": job, "title": title, "stats": stats,
         "translated_to": translate_to or "", "mode": mode},
    )
    bal = charge_user(user, cost, "clone", f"Document clone: {title} ({n_pages}p)")
    return jsonify({
        "job": job, "title": title, "stats": stats, "html": html,
        "tokens_used": cost, "balance": bal,
    })


@clone_bp.get("/api/clone/download/<job>")
def download(job: str):
    fmt = (request.args.get("format") or "docx").lower()
    safe = Path(job).name
    out = _work_dir()

    # Ownership: the job must belong to this user.
    uid = current_user()["id"]
    owned = any((get_artifacts().get(r["id"]) or {}).get("data", {}).get("job") == safe
                for r in get_artifacts().list(uid, kind="clone", limit=60))
    if not owned:
        return jsonify({"error": "Not found"}), 404

    # Visual clones only produce a PDF (the rebuilt page images).
    vis = out / f"{safe}.pdf"
    if vis.exists() and not (out / f"{safe}.html").exists():
        return send_file(str(vis), mimetype="application/pdf", as_attachment=True,
                         download_name=f"{safe}.pdf")

    if fmt == "html":
        p = out / f"{safe}.html"
        if not p.exists():
            return jsonify({"error": "Not found"}), 404
        return send_file(str(p), mimetype="text/html", as_attachment=True,
                         download_name=f"{safe}.html")
    if fmt == "pdf":
        p = out / f"{safe}.html"
        if not p.exists():
            return jsonify({"error": "Not found"}), 404
        try:
            pdf = cloner.to_pdf(p.read_text(encoding="utf-8"))
        except Exception:
            logger.exception("Clone PDF render failed")
            return jsonify({"error": "Could not build the PDF."}), 500
        return send_file(io.BytesIO(pdf), mimetype="application/pdf",
                         as_attachment=True, download_name=f"{safe}.pdf")
    p = out / f"{safe}.docx"
    if not p.exists():
        return jsonify({"error": "Word file unavailable for this document."}), 404
    return send_file(
        str(p),
        mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        as_attachment=True, download_name=f"{safe}.docx")



# --------------------------------------------------------------- image export

PAPER_MM = {"a4": (210, 297), "a3": (297, 420), "letter": (215.9, 279.4)}
MAX_EXPORT_PX = 10000          # keep one page under ~300 MB of RGB pixels


@clone_bp.get("/api/clone/export/<job>")
def export(job: str):
    """Re-export a design-preserved clone at a chosen size.

    The redraw comes back around 1024px, so anything larger is a genuine upscale
    — `/api/clone/size/<job>` reports the true pixel size so the UI can say so
    rather than implying detail that is not there.
    """
    safe = Path(job).name
    out = _work_dir()
    pages = sorted(out.glob(f"{safe}_p*.png"))
    if not pages:
        return jsonify({"error": "This clone has no re-exportable pages. "
                                 "Re-run it with “Keep the design”."}), 404

    fmt = (request.args.get("format") or "png").lower()
    paper = (request.args.get("paper") or "").lower()
    try:
        dpi = max(72, min(600, int(request.args.get("dpi") or 300)))
        want_w = int(request.args.get("w") or 0)
        want_h = int(request.args.get("h") or 0)
        scale = float(request.args.get("scale") or 0)
    except ValueError:
        return jsonify({"error": "Bad size values."}), 400

    from PIL import Image
    imgs = []
    for pth in pages:
        im = Image.open(pth)
        imgs.append(im.convert("RGB") if im.mode != "RGB" else im)

    def target(im):
        w, h = im.size
        if paper in PAPER_MM:                       # fit inside the sheet at dpi
            pw, ph = PAPER_MM[paper]
            box = (int(pw / 25.4 * dpi), int(ph / 25.4 * dpi))
            r = min(box[0] / w, box[1] / h)
            return max(1, int(w * r)), max(1, int(h * r))
        if want_w and want_h:
            return want_w, want_h                   # explicit, aspect may change
        if want_w:                                  # lock the aspect ratio
            return want_w, max(1, round(h * want_w / w))
        if want_h:
            return max(1, round(w * want_h / h)), want_h
        if scale and scale > 0:
            return max(1, round(w * scale)), max(1, round(h * scale))
        return w, h

    resized = []
    for im in imgs:
        tw, th = target(im)
        if max(tw, th) > MAX_EXPORT_PX:
            return jsonify({"error": f"That size is too large — keep both sides "
                                     f"under {MAX_EXPORT_PX} pixels."}), 400
        resized.append(im if (tw, th) == im.size
                       else im.resize((tw, th), Image.LANCZOS))

    title = request.args.get("title") or safe
    stem = re.sub(r"[^\w\s.-]", "", title).strip()[:80] or "clone"

    if fmt == "pdf":
        buf = io.BytesIO()
        resized[0].save(buf, format="PDF", save_all=True,
                        append_images=resized[1:], resolution=float(dpi))
        buf.seek(0)
        return send_file(buf, mimetype="application/pdf", as_attachment=True,
                         download_name=f"{stem} ({dpi} dpi).pdf")

    if len(resized) == 1:
        buf = io.BytesIO()
        resized[0].save(buf, format="PNG", dpi=(dpi, dpi))
        buf.seek(0)
        return send_file(buf, mimetype="image/png", as_attachment=True,
                         download_name=f"{stem}.png")

    # Several pages — hand back a zip so nothing is silently dropped.
    import zipfile
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", zipfile.ZIP_DEFLATED) as z:
        for i, im in enumerate(resized, 1):
            b = io.BytesIO()
            im.save(b, format="PNG", dpi=(dpi, dpi))
            z.writestr(f"{stem} - page {i}.png", b.getvalue())
    zbuf.seek(0)
    return send_file(zbuf, mimetype="application/zip", as_attachment=True,
                     download_name=f"{stem} (PNG).zip")


@clone_bp.get("/api/clone/size/<job>")
def export_size(job: str):
    """True pixel size of the redrawn pages, so the UI can flag upscaling."""
    out = _work_dir()
    pages = sorted(out.glob(f"{Path(job).name}_p*.png"))
    if not pages:
        return jsonify({"exportable": False})
    from PIL import Image
    with Image.open(pages[0]) as im:
        w, h = im.size
    return jsonify({"exportable": True, "pages": len(pages), "w": w, "h": h})


@clone_bp.get("/api/clone/history")
def history():
    return jsonify({"items": get_artifacts().list(current_user()["id"], kind="clone", limit=50)})


@clone_bp.delete("/api/clone/history/<aid>")
def history_delete(aid: str):
    ok = get_artifacts().delete(aid, current_user()["id"])
    return (jsonify({"deleted": aid}) if ok else (jsonify({"error": "Not found"}), 404))
