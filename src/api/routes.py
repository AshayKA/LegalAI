"""
Flask routes for Catalyst Legal AI (v2).

Pages:
  GET  /                                  dashboard — Clients list
  GET  /client/<client_id>                Client profile — Matters list
  GET  /matter/<matter_id>                Matter detail — Documents list + chat
  GET  /doc/<doc_id>                      Document result page

JSON API:
  Clients:
    GET    /api/clients                   list clients
    POST   /api/clients                   create client {name, kind?}
    GET    /api/clients/<cid>             get client
    PATCH  /api/clients/<cid>             update {name?, kind?}
    DELETE /api/clients/<cid>             delete (cascades to matters)

  Matters:
    GET    /api/matters?client_id=<cid>   list matters
    POST   /api/matters                   create {client_id, name, matter_type?}
    GET    /api/matters/<mid>             get matter
    PATCH  /api/matters/<mid>             update {name?, matter_type?, status?}
    DELETE /api/matters/<mid>             delete (docs move to Inbox)

  Documents:
    POST   /api/upload                    multipart file upload
                                          form-field: matter_id (optional → Inbox)
    GET    /api/recents                   recents list (optional ?matter_id=)
    GET    /api/doc/<doc_id>              { meta, analysis }
    PATCH  /api/doc/<doc_id>              { matter_id } — move between matters
    DELETE /api/doc/<doc_id>              delete

  Chat / explain / report:
    POST   /api/chat                      sync answer
    POST   /api/chat/stream               SSE streaming
    POST   /api/eli15                     plain-English rewrite
    GET    /api/report.pdf/<doc_id>       PDF download

  GET    /healthz                          liveness
"""
from __future__ import annotations

import asyncio
import io as _io
import json
import logging
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict

from flask import (
    Blueprint, Response, abort, jsonify, redirect, render_template, request,
    send_file, stream_with_context, url_for,
)
from itsdangerous import URLSafeTimedSerializer

from ..analysis.prompts import ELI15_SYSTEM, build_eli15_user_message
from ..analysis.service import DocumentService
from ..auth import current_user, get_users
from ..chat.qa import get_chat
from ..config import get_settings
from ..core.usage import set_usage_kind, set_usage_user
from ..core.llm import get_llm
from ..ingestion.extractor import SUPPORTED_ALL
from ..storage.history import (
    INBOX_MATTER_ID, UNASSIGNED_CLIENT_ID, get_history, inbox_id,
)

logger = logging.getLogger(__name__)
bp = Blueprint("api", __name__)


# ---------------------------------------------------------- auth guard
# Every route in this blueprint requires a logged-in user, except the public
# liveness probe. Auth/login routes live in their own blueprint.
_PUBLIC_ENDPOINTS = {"api.healthz", "api.index_page", "api.share_report", "api.share_doc"}

# View-only share links: a signed token that grants read access to one report's
# PDF without logging in. Valid for 30 days.
SHARE_MAX_AGE = 60 * 60 * 24 * 30


def _share_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_settings().auth.secret_key, salt="share-link")


@bp.before_request
def _require_login():
    if request.endpoint in _PUBLIC_ENDPOINTS:
        return None
    u = current_user()
    if u:
        set_usage_user(u["id"])
        return None
    if request.path.startswith("/api/"):
        return jsonify({"error": "Authentication required"}), 401
    return redirect(url_for("auth.login_page", next=request.path))


def _uid() -> str:
    u = current_user()
    return u["id"] if u else ""


def _own_doc_or_404(doc_id: str):
    """Return the doc row if owned by the current user, else abort 404."""
    h = get_history()
    row = h.get(doc_id)
    if not row or h.owner_of_doc(doc_id) != _uid():
        abort(404)
    return row


def _own_matter_or_404(matter_id: str):
    h = get_history()
    row = h.get_matter(matter_id)
    if not row or h.owner_of_matter(matter_id) != _uid():
        abort(404)
    return row


def _own_client_or_404(client_id: str):
    h = get_history()
    row = h.get_client(client_id)
    if not row or h.owner_of_client(client_id) != _uid():
        abort(404)
    return row


def _images_to_pdf(blobs: list) -> bytes:
    """Combine several photos into a single multi-page PDF (one page per photo),
    so a document photographed across many images is analysed as ONE document."""
    from PIL import Image
    pages = []
    for b in blobs:
        img = Image.open(_io.BytesIO(b))
        if img.mode in ("RGBA", "P", "LA"):
            img = img.convert("RGB")
        elif img.mode != "RGB":
            img = img.convert("RGB")
        pages.append(img)
    if not pages:
        raise ValueError("no images")
    out = _io.BytesIO()
    pages[0].save(out, format="PDF", save_all=True, append_images=pages[1:])
    return out.getvalue()


def _bill_gate(feature: str, tokens: int):
    """Pre-flight wallet check. Returns (user, err_response). err is a 402 tuple
    if the balance is too low, else None."""
    from ..storage.wallet import sufficient
    user = current_user()
    if not sufficient(user, tokens):
        bal = get_users().balance(user)
        return user, (jsonify({
            "error": "insufficient_tokens",
            "message": f"This needs {tokens} tokens; you have {bal}. Please add credits.",
            "required": tokens, "available": bal,
        }), 402)
    return user, None


@bp.get("/wallet")
def wallet_page():
    from ..core.tokens import FEATURE_LABELS, get_config
    from ..storage.wallet import get_wallet
    u = current_user()
    cfg = get_config()
    return render_template(
        "wallet.html",
        packs=cfg.get("packs", []),
        costs=cfg.get("feature_costs", {}),
        feature_labels=FEATURE_LABELS,
        txns=get_wallet().transactions(_uid(), limit=40),
    )


@bp.get("/api/wallet")
def api_wallet():
    from ..storage.wallet import get_wallet
    u = current_user()
    return jsonify({
        "balance": get_users().balance(u),
        "unlimited": get_users().is_unlimited(u),
        "transactions": get_wallet().transactions(_uid(), limit=30),
    })


# ----------------------------------------------------- service singletons

_doc_service = None


def doc_service() -> DocumentService:
    global _doc_service
    if _doc_service is None:
        _doc_service = DocumentService()
    return _doc_service


# ================================================================= PAGES

@bp.get("/home")
def home_page():
    """The marketing/home page — viewable by logged-in users too (sidebar 'Home')."""
    return render_template("landing.html")


@bp.get("/")
def index_page():
    """Public landing page when logged out; dashboard when logged in."""
    if not current_user():
        return render_template("landing.html")
    h = get_history()
    uid = _uid()
    h.ensure_workspace(uid)
    return render_template(
        "index.html",
        clients=h.list_clients(user_id=uid),
        counts=h.counts(user_id=uid),
        recents=h.list_recent(limit=8, user_id=uid),
    )


_PLAN_NAMES = {5: "Free Trial", 100: "Professional", 300: "Business"}


def _plan_name(user: Dict[str, Any]) -> str:
    from ..auth.users import UNLIMITED
    dl = user.get("doc_limit")
    if dl == UNLIMITED:
        return "Unlimited"
    return _PLAN_NAMES.get(dl, f"Custom ({dl} documents)")


def _recent_activity(uid: str):
    """Combined last-5-days feed across analyses, comparisons and built docs."""
    from datetime import datetime, timedelta
    from ..storage.artifacts import get_artifacts
    items = []
    for d in get_history().list_recent(limit=40, user_id=uid):
        items.append({"kind": "Analysis", "icon": "file-text",
                      "title": d.get("original_filename") or "Document",
                      "subtitle": d.get("document_type") or "",
                      "when": d.get("uploaded_at"), "link": f"/doc/{d.get('doc_id')}"})
    for a in get_artifacts().list(uid, limit=40):
        if a.get("kind") == "compare":
            items.append({"kind": "Comparison", "icon": "git-compare-arrows",
                          "title": a.get("title") or "Comparison",
                          "subtitle": a.get("subtitle") or "",
                          "when": a.get("created_at"), "link": "/contract-intelligence"})
        else:
            items.append({"kind": "Document", "icon": "file-pen-line",
                          "title": a.get("title") or "Document",
                          "subtitle": a.get("subtitle") or "",
                          "when": a.get("created_at"), "link": "/ai-document-builder"})

    def _parse(s):
        try:
            return datetime.fromisoformat((s or "").replace("Z", ""))
        except (ValueError, TypeError):
            return None

    cutoff = datetime.utcnow() - timedelta(days=5)
    for it in items:
        it["dt"] = _parse(it.get("when"))
    recent = [it for it in items if it["dt"] and it["dt"] >= cutoff]
    recent.sort(key=lambda x: x["dt"], reverse=True)
    return recent[:20]


CATALYSTGPT_SYSTEM = (
    "You are CatalystGPT, a friendly, knowledgeable assistant inside Catalyst "
    "LegalAI — a document-intelligence platform used mostly in India. You help "
    "users understand legal, HR, real-estate and business documents and "
    "concepts in plain, simple language.\n\n"
    "Guidelines:\n"
    "- Be clear, concise and practical. Prefer short paragraphs and bullet points.\n"
    "- Use simple words; avoid heavy jargon, and explain any legal term you use.\n"
    "- Assume the Indian context (₹, Indian law and conventions) unless told otherwise.\n"
    "- If a question needs the user's own document, suggest they pick one of their "
    "documents using the selector so you can answer from it.\n"
    "- You are NOT a substitute for a qualified lawyer. For anything consequential, "
    "add a brief reminder to consult a professional.\n"
    "- If you are unsure, say so rather than inventing facts."
)


@bp.get("/catalystgpt")
def catalystgpt_page():
    uid = _uid()
    docs = [
        {"doc_id": d.get("doc_id"), "name": d.get("original_filename")}
        for d in get_history().list_recent(limit=50, user_id=uid)
        if d.get("status") == "ready"
    ]
    return render_template("catalystgpt.html", docs=docs)


@bp.post("/api/catalystgpt/chat")
def catalystgpt_chat():
    data = request.get_json(silent=True) or {}
    message = (data.get("message") or "").strip()
    doc_id = (data.get("doc_id") or "").strip()
    history = data.get("history") or []
    reply_lang = (data.get("reply_lang") or "en").lower()
    if reply_lang not in CHAT_LANGS:
        reply_lang = "en"
    if not message:
        return jsonify({"error": "Empty message"}), 400

    from ..core.tokens import cost as token_cost
    from ..storage.wallet import charge_user
    set_usage_kind("chat")
    gpt_cost = token_cost("catalystgpt")
    user, err = _bill_gate("catalystgpt", gpt_cost)
    if err:
        return err

    # Document-grounded answer when the user picked one of their documents.
    if doc_id:
        h = get_history()
        if h.owner_of_doc(doc_id) != _uid():
            return jsonify({"error": "Document not found"}), 404
        try:
            res = get_chat().answer(doc_id, message, reply_lang=reply_lang)
        except Exception:
            logger.exception("CatalystGPT doc answer failed")
            return jsonify({"error": "Sorry, I couldn't read that document just now."}), 500
        bal = charge_user(user, gpt_cost, "catalystgpt", "CatalystGPT (document)")
        return jsonify({"answer": res.answer, "grounded": True,
                        "reply_lang": reply_lang, "balance": bal})

    # General assistant: short rolling history + the new question.
    system = CATALYSTGPT_SYSTEM
    if reply_lang != "en":
        # NATIVE_VOCAB_RULE stops the model transliterating ordinary English words
        # into the target script, which reads badly in Kannada and Hindi.
        system += (f"\n\nIMPORTANT: Write your entire reply in {CHAT_LANGS[reply_lang]}, "
                   f"whatever language the question is asked in. Keep proper nouns, "
                   f"brand names, numbers, ₹ amounts and dates as they are."
                   + NATIVE_VOCAB_RULE)
    messages = [{"role": "system", "content": system}]
    for turn in history[-6:]:
        role = "assistant" if turn.get("role") == "assistant" else "user"
        content = (turn.get("content") or "").strip()
        if content:
            messages.append({"role": role, "content": content[:4000]})
    messages.append({"role": "user", "content": message})
    try:
        answer = get_llm().complete(
            messages,
            max_tokens=get_settings().llm.max_tokens,
            temperature=get_settings().llm.chat_temperature,
        )
    except Exception:
        logger.exception("CatalystGPT general answer failed")
        return jsonify({"error": "Sorry, something went wrong. Please try again."}), 500
    bal = charge_user(user, gpt_cost, "catalystgpt", "CatalystGPT (general)")
    return jsonify({"answer": answer, "grounded": False,
                    "reply_lang": reply_lang, "balance": bal})


NATIVE_VOCAB_RULE = (
    "\nUse natural, NATIVE vocabulary in the target language. Do NOT transliterate an "
    "ordinary English word into the target script when a standard native word exists "
    "— in Kannada write ವಿನ್ಯಾಸ for 'design' (not ಡಿಸೈನ್), ವ್ಯವಸ್ಥೆ for 'system', "
    "ಬಾಗಿಲುಗಳು for 'doors'. Transliterate ONLY genuine proper nouns and brand names "
    "(company names, product names, people, places), which stay as they are."
)

TRANSLATE_SYSTEM = (
    "You are an expert translator for legal and business documents in the Indian "
    "context. Translate the user's text faithfully and naturally into the requested "
    "language, preserving meaning, tone, structure and formatting (headings, lists, "
    "numbered clauses). Keep proper nouns, monetary amounts, dates and numbers EXACTLY "
    "as in the source. Do not add commentary, notes or explanations — output ONLY the "
    "translated document." + NATIVE_VOCAB_RULE
)
_LANG_NAMES = {"en": "English", "hi": "Hindi (Devanagari script)", "kn": "Kannada (Kannada script)"}

# CatalystGPT can reply in any of these; the browser also speaks them aloud.
CHAT_LANGS = {
    "en": "English",
    "hi": "Hindi, in the Devanagari script",
    "kn": "Kannada, in the Kannada script",
    "ta": "Tamil, in the Tamil script",
    "te": "Telugu, in the Telugu script",
    "ml": "Malayalam, in the Malayalam script",
    "mr": "Marathi, in the Devanagari script",
}


def _document_text(doc_id: str) -> str:
    """Reassemble a document's full text from its stored chunks, in reading order."""
    import re
    from ..core.vectorstore import get_vectorstore
    chunks = get_vectorstore().get_all_chunks(doc_id)

    def _key(c):
        page = c.metadata.get("page_num") or 0
        m = re.search(r"(\d+)$", c.chunk_id or "")
        return (page, int(m.group(1)) if m else 0)

    chunks.sort(key=_key)
    return "\n\n".join(c.text for c in chunks if c.text)


@bp.get("/translate")
def translate_page():
    uid = _uid()
    docs = [
        {"doc_id": d.get("doc_id"), "name": d.get("original_filename")}
        for d in get_history().list_recent(limit=50, user_id=uid)
        if d.get("status") == "ready"
    ]
    return render_template("translate.html", docs=docs)


def _extract_uploaded_text(filename: str, data: bytes) -> str:
    """Text from an uploaded file: vision OCR for images (with ⟦⟧ uncertainty
    markers), the ingestion extractor for PDF/Word, plain decode for .txt."""
    import os
    import tempfile
    ext = Path(filename).suffix.lower()
    if ext in _OCR_IMAGE_EXT:
        text, _low_confidence = _vision_ocr_page(_OCR_IMAGE_EXT[ext], data)
        return text
    if ext == ".txt":
        return data.decode("utf-8", errors="replace")
    from ..ingestion.extractor import DocumentExtractor
    with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
        tmp.write(data)
        tmp_path = tmp.name
    try:
        pages, _ = DocumentExtractor().extract(tmp_path)
        return "\n\n".join(p.text for p in pages if p.text)
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


# Indic scripts cost far more output tokens per character than English, so a
# whole multi-page document cannot come back in one completion — it gets cut off
# mid-way with no error, which reads as "only the first page was translated".
# Translate in chunks split on paragraph boundaries instead.
_TRANSLATE_CHUNK_CHARS = {"kn": 3500, "hi": 3500, "en": 7000}


def _split_for_translation(text: str, limit: int) -> list[str]:
    """Split on blank lines, then lines, keeping each chunk under `limit`."""
    if len(text) <= limit:
        return [text] if text.strip() else []
    chunks: list[str] = []
    buf = ""
    for para in text.split("\n\n"):
        if len(para) > limit:                      # a single huge paragraph
            if buf:
                chunks.append(buf); buf = ""
            for line in para.splitlines(keepends=True):
                # A line can itself exceed the limit (OCR output often has no
                # line breaks at all) — fall back to a hard character split.
                while len(line) > limit:
                    take = limit - len(buf)
                    if take <= 0:
                        chunks.append(buf); buf = ""; take = limit
                    cut = line.rfind(" ", 0, take)
                    cut = cut if cut > limit // 2 else take
                    buf += line[:cut]
                    chunks.append(buf); buf = ""
                    line = line[cut:]
                if len(buf) + len(line) > limit and buf:
                    chunks.append(buf); buf = ""
                buf += line
            continue
        block = (buf + "\n\n" + para) if buf else para
        if len(block) > limit:
            chunks.append(buf); buf = para
        else:
            buf = block
    if buf:
        chunks.append(buf)
    return [c for c in chunks if c.strip()]


@bp.post("/api/translate")
def api_translate():
    title = "Translated document"
    source = ""

    if request.files.get("file"):
        # Uploaded file → extract its text first (image OCR / PDF / Word / txt).
        f = request.files["file"]
        target = (request.form.get("target_lang") or "en").lower()
        ext = Path(f.filename or "").suffix.lower()
        allowed = set(_OCR_IMAGE_EXT) | {".pdf", ".docx", ".txt"}
        if ext == ".doc":
            return jsonify({"error": "That is an old Word 97-2003 file. Please save it "
                                     "as .DOCX or PDF and upload again."}), 400
        if ext not in allowed:
            return jsonify({"error": "Unsupported file. Use an image, PDF, Word or text file."}), 400
        title = "Translated — " + (Path(f.filename).stem or "document")
        try:
            source = _extract_uploaded_text(f.filename, f.read())
        except Exception:
            logger.exception("Translate extract failed for %s", f.filename)
            return jsonify({"error": "Could not read that file. If it is a scanned "
                                     "document, try uploading it as a photo."}), 500
        if not (source or "").strip():
            return jsonify({"error": "No text was found in that file. If it is a scan, "
                                     "upload the page as a photo and we will read it."}), 400
    else:
        data = request.get_json(silent=True) or {}
        target = (data.get("target_lang") or "en").lower()
        doc_id = (data.get("doc_id") or "").strip()
        if doc_id:
            h = get_history()
            if h.owner_of_doc(doc_id) != _uid():
                return jsonify({"error": "Document not found"}), 404
            row = h.get(doc_id)
            title = "Translated — " + ((row or {}).get("original_filename") or "document")
            source = _document_text(doc_id)
        else:
            source = (data.get("text") or "").strip()

    if target not in ("en", "hi", "kn"):
        target = "en"
    if not source.strip():
        return jsonify({"error": "Nothing to translate. Upload a file or paste some text."}), 400

    truncated = len(source) > 40000
    source = source[:40000]

    # ---- Wallet: charged per ~1,000 words of source text -------------------
    from ..core.tokens import estimate as token_estimate
    from ..storage.wallet import charge_user
    words = len(source.split())
    tr_cost = token_estimate("translate", words=words)
    user, err = _bill_gate("translate", tr_cost)
    if err:
        return err

    set_usage_kind("translate")
    chunks = _split_for_translation(source, _TRANSLATE_CHUNK_CHARS.get(target, 3500))
    instruction = (
        f"Translate the following into {_LANG_NAMES[target]}. Preserve structure, "
        f"headings, lists, names, numbers and dates. Output ONLY the translation.\n"
        f"Some words may be wrapped in ⟦ ⟧ brackets — these were unclear in the "
        f"original. Wrap the corresponding translated words in ⟦ ⟧ too, and use these "
        f"brackets ONLY there. If there are none, do not add any.\n"
    )
    parts: List[str] = []
    try:
        for i, chunk in enumerate(chunks):
            more = ""
            if len(chunks) > 1:
                more = (f"\nThis is part {i + 1} of {len(chunks)} of one document. "
                        f"Translate ONLY this part. Do not add an introduction, a "
                        f"summary, or any note about the split.\n")
            parts.append(get_llm().complete(
                [{"role": "system", "content": TRANSLATE_SYSTEM},
                 {"role": "user", "content": f"{instruction}{more}\n---\n{chunk}"}],
                max_tokens=get_settings().llm.max_tokens, temperature=0.1))
    except Exception:
        logger.exception("Translation failed")
        return jsonify({"error": "Translation failed. Please try again."}), 500
    out = "\n\n".join(p.strip() for p in parts if p and p.strip())
    bal = charge_user(user, tr_cost, "translate", f"Translate → {target.upper()} ({words} words)")
    return jsonify({"translated": out, "original": source, "title": title,
                    "target_lang": target, "truncated": truncated,
                    "tokens_used": tr_cost, "balance": bal})


TRANSLATION_REVIEW_SYSTEM = (
    "You are a meticulous bilingual reviewer. You are given a SOURCE text and its "
    "TRANSLATION. Suggest concrete improvements to the translation.\n"
    "Return ONLY JSON: {\"suggestions\":[{\"original\":\"exact snippet from the "
    "translation to replace\",\"suggestion\":\"the improved wording\",\"reason\":"
    "\"short why, max 12 words\"}]}\n"
    "Rules: give at most 6 suggestions, highest impact first. 'original' MUST be an "
    "exact substring of the translation so it can be found and replaced. Focus on "
    "mistranslations, wrong names/numbers, awkward phrasing and tone. If the "
    "translation is already good, return an empty list."
)


WORD_ALT_SYSTEM = (
    "You are a bilingual editor. The user clicked ONE word or short phrase in a "
    "translated document and wants better options for it.\n"
    "Return ONLY JSON: {\"alternatives\":[{\"word\":\"replacement\",\"note\":\"3-6 word "
    "gloss of the nuance, in English\"}]}\n"
    "Give 3-5 options, best first, all valid in the sentence's context and in the SAME "
    "language/script as the clicked word. Prefer natural native vocabulary over "
    "transliterated English (e.g. Kannada ವಿನ್ಯಾಸ rather than ಡಿಸೈನ್). "
    "If the word is a proper noun or brand name, say so by returning it unchanged as "
    "the first option."
)


@bp.post("/api/translate/word")
def api_translate_word():
    """Alternatives for one clicked word — powers the inline suggestion box."""
    data = request.get_json(silent=True) or {}
    word = (data.get("word") or "").strip()
    context = (data.get("context") or "").strip()
    if not word:
        return jsonify({"error": "No word selected."}), 400

    from ..storage.wallet import charge_user
    cost = 1                      # deliberately tiny — this is a per-word helper
    user, err = _bill_gate("translate_word", cost)
    if err:
        return err

    set_usage_kind("translate")
    try:
        raw = get_llm().complete_json(
            [{"role": "system", "content": WORD_ALT_SYSTEM},
             {"role": "user", "content":
                 f"Clicked word/phrase: {word}\n\nSurrounding sentence:\n{context[:1200]}"}],
            max_tokens=600, temperature=0.2,
        )
    except Exception:
        logger.exception("Word alternatives failed")
        return jsonify({"error": "Could not fetch suggestions."}), 500

    alts = []
    for a in (raw.get("alternatives") or [])[:5]:
        w = (a.get("word") or "").strip()
        if w:
            alts.append({"word": w, "note": (a.get("note") or "").strip()})
    bal = charge_user(user, cost, "translate", f"Word options: {word[:30]}")
    return jsonify({"alternatives": alts, "balance": bal})


@bp.post("/api/translate/review")
def api_translate_review():
    """Suggest improvements for a translation the user is editing."""
    data = request.get_json(silent=True) or {}
    translated = (data.get("translated") or "").strip()
    original = (data.get("original") or "").strip()
    if not translated:
        return jsonify({"error": "Nothing to review yet."}), 400

    from ..core.tokens import cost as token_cost
    from ..storage.wallet import charge_user
    cost = token_cost("summarize")          # light-weight review action
    user, err = _bill_gate("translate_review", cost)
    if err:
        return err

    set_usage_kind("translate")
    # Six suggestions do not need the whole document, and a long Indic pair used
    # to eat the entire token budget on reasoning — the model then returned an
    # empty string, which failed JSON parsing and surfaced as a 500. Send a
    # smaller slice, allow a bigger reply, and never hard-fail the panel.
    try:
        raw = get_llm().complete_json(
            [{"role": "system", "content": TRANSLATION_REVIEW_SYSTEM},
             {"role": "user", "content":
                 f"SOURCE:\n{original[:6000]}\n\nTRANSLATION:\n{translated[:6000]}"}],
            max_tokens=4000, temperature=0.1,
        )
    except Exception:
        logger.exception("Translation review failed")
        return jsonify({
            "suggestions": [],
            "message": "No suggestions this time — the document may be too long to "
                       "review in one go. Try selecting a shorter section.",
        })
    if not isinstance(raw, dict):
        raw = {}

    out = []
    for s in (raw.get("suggestions") or [])[:6]:
        o, sug = (s.get("original") or "").strip(), (s.get("suggestion") or "").strip()
        if o and sug and o in translated:
            out.append({"original": o, "suggestion": sug,
                        "reason": (s.get("reason") or "").strip()})
    bal = charge_user(user, cost, "translate", "Translation suggestions")
    return jsonify({"suggestions": out, "tokens_used": cost, "balance": bal})


OCR_PROMPT = (
    "You are a precise OCR engine. Read the image and extract ALL text exactly as it "
    "appears — including handwritten text. Preserve the original language and script "
    "(English, Hindi/Devanagari, or Kannada), along with paragraphs and line breaks. "
    "Do NOT translate, summarise, correct or add anything.\n"
    "If a word or short phrase is genuinely unclear or hard to read, still give your "
    "best guess, but wrap ONLY that uncertain word/phrase in special brackets exactly "
    "like ⟦this⟧. Use these brackets ONLY for text you are unsure about — never for "
    "text you can read confidently.\n"
    "Output ONLY the extracted text, nothing else."
)
_OCR_IMAGE_EXT = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
                  ".webp": "image/webp", ".bmp": "image/bmp", ".tif": "image/tiff",
                  ".tiff": "image/tiff", ".gif": "image/gif"}
_OCR_MAX_PAGES = 12


def _ocr_images_from_upload(filename: str, data: bytes):
    """Yield (mime, png/image bytes) for each page/image to OCR."""
    ext = Path(filename).suffix.lower()
    if ext == ".pdf":
        import fitz  # PyMuPDF
        with fitz.open(stream=data, filetype="pdf") as doc:
            for i, page in enumerate(doc):
                if i >= _OCR_MAX_PAGES:
                    break
                pix = page.get_pixmap(matrix=fitz.Matrix(200 / 72, 200 / 72), alpha=False)
                yield "image/png", pix.tobytes("png")
    elif ext in _OCR_IMAGE_EXT:
        yield _OCR_IMAGE_EXT[ext], data


def _vision_ocr_page(mime: str, img: bytes):
    """Read one page/image. Uses the shared hardened OCR (upscaling, narration
    stripping, repetition detection + retry). Returns (text, low_confidence)."""
    from ..core.vision import last_was_low_confidence, ocr_image_bytes
    text, ok = ocr_image_bytes(img, mime)
    return (text if ok else ""), last_was_low_confidence()


@bp.get("/image-to-text")
def ocr_page():
    return render_template("ocr.html")


@bp.post("/api/ocr")
def api_ocr():
    # Accept one OR many files (multiple photos = pages of one document, in order).
    files = request.files.getlist("files")
    if not files and request.files.get("file"):
        files = [request.files["file"]]
    files = [f for f in files if f and f.filename]
    if not files:
        return jsonify({"error": "Please choose an image or PDF."}), 400

    images = []  # (mime, bytes) across all files, in the order given
    for f in files:
        ext = Path(f.filename).suffix.lower()
        if ext != ".pdf" and ext not in _OCR_IMAGE_EXT:
            return jsonify({"error": f"Unsupported file '{f.filename}'. Use JPG, PNG, WEBP, TIFF or PDF."}), 400
        data = f.read()
        if not data:
            continue
        images.extend(_ocr_images_from_upload(f.filename, data))
    if not images:
        return jsonify({"error": "Could not read those files."}), 400
    images = images[:_OCR_MAX_PAGES]

    # ---- Wallet: charged per page ------------------------------------------
    from ..core.tokens import estimate as token_estimate
    from ..storage.wallet import charge_user
    ocr_cost = token_estimate("ocr", pages=len(images))
    user, err = _bill_gate("ocr", ocr_cost)
    if err:
        return err

    set_usage_kind("ocr")
    try:
        parts, failed, ok_pages, low_conf = [], [], 0, False
        multi = len(images) > 1
        for i, (mime, img) in enumerate(images, start=1):
            txt, weak = _vision_ocr_page(mime, img)
            low_conf = low_conf or weak
            if txt.strip():
                ok_pages += 1
                parts.append(f"--- Page {i} ---\n{txt}" if multi else txt)
            else:
                failed.append(i)
        text = "\n\n".join(parts)
    except Exception:
        logger.exception("OCR failed")
        return jsonify({"error": "Text extraction failed. Please try another file."}), 500

    if not text.strip():
        return jsonify({"error": (
            "We couldn't read this image reliably. This usually happens with "
            "handwriting or low-quality photos. Try a sharper, well-lit photo taken "
            "straight-on with the page filling the frame — and note that handwritten "
            "Kannada/Hindi is currently at the limit of what the AI can read accurately."
        )}), 422

    stem = Path(files[0].filename).stem
    title = "Extracted text — " + stem + (f" (+{len(files) - 1} more)" if len(files) > 1 else "")
    # Only charge for pages we could actually read.
    charged = token_estimate("ocr", pages=ok_pages)
    bal = charge_user(user, charged, "ocr", f"Image to text ({ok_pages} page(s))")
    return jsonify({"text": text, "pages": ok_pages, "title": title,
                    "unreadable_pages": failed, "low_confidence": low_conf,
                    "tokens_used": charged, "balance": bal})


@bp.get("/profile")
def profile_page():
    users = get_users()
    u = current_user()
    return render_template(
        "profile.html",
        plan_name=_plan_name(u),
        remaining=users.remaining(u),
        activity=_recent_activity(_uid()),
    )


@bp.post("/api/profile/phone")
def update_profile_phone():
    phone = (request.get_json(silent=True) or {}).get("phone") or request.form.get("phone") or ""
    try:
        get_users().set_phone(_uid(), phone)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"ok": True})


@bp.get("/client/<client_id>")
def client_page(client_id: str):
    h = get_history()
    client = _own_client_or_404(client_id)
    return render_template(
        "client.html",
        client=client,
        matters=h.list_matters(client_id=client_id, user_id=_uid()),
    )


@bp.get("/matter/<matter_id>")
def matter_page(matter_id: str):
    h = get_history()
    matter = _own_matter_or_404(matter_id)
    return render_template(
        "matter.html",
        matter=matter,
        documents=h.list_recent(matter_id=matter_id, limit=200),
        counts=h.counts(matter_id=matter_id),
    )


@bp.get("/doc/<doc_id>")
def doc_page(doc_id: str):
    h = get_history()
    row = _own_doc_or_404(doc_id)
    lang = (request.args.get("lang") or "en").lower()
    if lang not in ("en", "hi", "kn"):
        lang = "en"
    analysis = (
        doc_service().load_analysis(doc_id, language=lang)
        if row.get("status") == "ready" else None
    )
    return render_template(
        "doc.html",
        doc=row,
        analysis=analysis,
        view_language=lang,
    )


# =============================================================== HEALTH

@bp.get("/healthz")
def healthz():
    return jsonify({"status": "ok", "version": "0.2.0"})


# ============================================================== CLIENTS

@bp.get("/api/clients")
def api_list_clients():
    h = get_history()
    q = request.args.get("q", "").strip()
    return jsonify({"clients": h.list_clients(q=q, user_id=_uid())})


@bp.post("/api/clients")
def api_create_client():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "Missing 'name'"}), 400
    kind = data.get("kind")
    if kind not in (None, "", "individual", "company"):
        return jsonify({"error": "kind must be 'individual' or 'company'"}), 400
    client_id = get_history().add_client(
        name=name, kind=(kind or None), user_id=_uid()
    )
    return jsonify({"client_id": client_id}), 201


@bp.get("/api/clients/<client_id>")
def api_get_client(client_id: str):
    row = _own_client_or_404(client_id)
    return jsonify(row)


@bp.patch("/api/clients/<client_id>")
def api_update_client(client_id: str):
    _own_client_or_404(client_id)
    data = request.get_json(silent=True) or {}
    try:
        get_history().update_client(
            client_id,
            name=(data.get("name") or None),
            kind=(data.get("kind") or None),
        )
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"updated": client_id})


@bp.delete("/api/clients/<client_id>")
def api_delete_client(client_id: str):
    h = get_history()
    _own_client_or_404(client_id)
    # Cascade-delete docs in this client's matters before SQL cascades the rows
    svc = doc_service()
    for m in h.list_matters(client_id=client_id):
        for d in h.list_recent(matter_id=m["matter_id"], limit=10_000):
            svc.delete(d["doc_id"])
    try:
        h.delete_client(client_id)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"deleted": client_id})


# ============================================================== MATTERS

@bp.get("/api/matters")
def api_list_matters():
    h = get_history()
    client_id = request.args.get("client_id") or None
    q = request.args.get("q", "").strip()
    return jsonify({
        "matters": h.list_matters(client_id=client_id, q=q, user_id=_uid())
    })


@bp.post("/api/matters")
def api_create_matter():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    client_id = (data.get("client_id") or "").strip()
    if not name or not client_id:
        return jsonify({"error": "Missing 'name' or 'client_id'"}), 400
    matter_type = data.get("matter_type")
    if matter_type not in (None, "", "contract", "property", "other"):
        return jsonify({
            "error": "matter_type must be 'contract', 'property', or 'other'"
        }), 400
    h = get_history()
    _own_client_or_404(client_id)
    matter_id = h.add_matter(
        client_id=client_id,
        name=name,
        matter_type=(matter_type or None),
    )
    return jsonify({"matter_id": matter_id}), 201


@bp.get("/api/matters/<matter_id>")
def api_get_matter(matter_id: str):
    row = _own_matter_or_404(matter_id)
    return jsonify(row)


@bp.patch("/api/matters/<matter_id>")
def api_update_matter(matter_id: str):
    _own_matter_or_404(matter_id)
    data = request.get_json(silent=True) or {}
    try:
        get_history().update_matter(
            matter_id,
            name=(data.get("name") or None),
            matter_type=(data.get("matter_type") or None),
            status=(data.get("status") or None),
        )
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"updated": matter_id})


@bp.delete("/api/matters/<matter_id>")
def api_delete_matter(matter_id: str):
    _own_matter_or_404(matter_id)
    try:
        get_history().delete_matter(matter_id)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"deleted": matter_id})


# ============================================================ DOCUMENTS

@bp.post("/api/upload")
def api_upload():
    """
    Kick off the pipeline in a background thread and return a job_id
    immediately. Browser polls /api/jobs/<job_id> for live progress.
    """
    import threading
    from ..analysis.progress import get_progress

    # ---- Wallet gate: need enough tokens for a review -------------------
    from ..core.tokens import cost as token_cost
    from ..storage.wallet import charge_user, sufficient
    users = get_users()
    user = current_user()
    review_cost = token_cost("review")
    if not sufficient(user, review_cost):
        return jsonify({
            "error": "insufficient_tokens",
            "message": f"This needs {review_cost} tokens; you have {users.balance(user)}. Please add credits.",
            "required": review_cost,
            "available": users.balance(user),
        }), 402  # Payment Required

    # Accept a single file, or several photos that form ONE document.
    files = [x for x in request.files.getlist("files") if x and x.filename]
    if not files:
        f = request.files.get("file")
        if not f or not f.filename:
            return jsonify({"error": "No file in request (form field 'file')"}), 400
        files = [f]

    for x in files:
        ext = Path(x.filename).suffix.lower()
        if ext not in SUPPORTED_ALL:
            return jsonify({
                "error": f"Unsupported file type {ext!r}. "
                         f"Supported: {sorted(SUPPORTED_ALL)}"
            }), 400

    merged_pdf: Optional[bytes] = None
    if len(files) > 1:
        if not all(Path(x.filename).suffix.lower() in _OCR_IMAGE_EXT for x in files):
            return jsonify({
                "error": "When uploading several files at once they must all be images "
                         "(pages of the same document)."
            }), 400
        try:
            merged_pdf = _images_to_pdf([x.read() for x in files])
        except Exception:
            logger.exception("Merging photo pages failed")
            return jsonify({"error": "Could not combine those photos. Please try again."}), 400
    f = files[0]

    # Default to the user's own Inbox; verify ownership of any explicit matter.
    h = get_history()
    h.ensure_workspace(_uid())
    matter_id = request.form.get("matter_id") or inbox_id(_uid())
    if h.owner_of_matter(matter_id) != _uid():
        return jsonify({"error": "Matter not found"}), 404

    # Persist the upload to a temp file synchronously (Flask closes the
    # request stream after returning, so we can't read it from a thread).
    tmp_dir = Path(tempfile.mkdtemp(prefix="legalai_upload_"))
    if merged_pdf is not None:
        fname = f"{Path(f.filename).stem} (+{len(files) - 1} pages).pdf"
        tmp_path = tmp_dir / fname
        tmp_path.write_bytes(merged_pdf)
    else:
        fname = f.filename
        tmp_path = tmp_dir / fname
        f.save(str(tmp_path))

    progress = get_progress()
    job_id = progress.new(filename=fname, matter_id=matter_id)
    svc = doc_service()
    uid = _uid()

    def _worker():
        # Background thread starts with an empty context — attribute usage here.
        set_usage_user(uid)
        set_usage_kind("analysis")
        try:
            svc.process_upload(
                tmp_path, original_filename=fname,
                matter_id=matter_id, job_id=job_id,
            )
            # Charge only after a successful analysis (no refund logic needed).
            charge_user(user, review_cost, "review", f"Review: {fname}")
        except Exception as e:  # last-resort safety net
            logger.exception("Upload worker crashed for %s", fname)
            progress.update(job_id, stage="error", error=str(e))
        finally:
            try:
                shutil.rmtree(tmp_dir, ignore_errors=True)
            except Exception:
                pass
            progress.gc()

    threading.Thread(target=_worker, daemon=True).start()
    return jsonify({"job_id": job_id, "matter_id": matter_id}), 202


@bp.get("/api/jobs/<job_id>")
def api_job(job_id: str):
    """Live progress for an in-flight upload."""
    from ..analysis.progress import get_progress
    j = get_progress().get(job_id)
    if not j:
        return jsonify({"error": "Unknown job"}), 404
    return jsonify({
        "job_id": j.job_id,
        "stage": j.stage,
        "label": j.label,
        "percent": j.percent,
        "doc_id": j.doc_id,
        "matter_id": j.matter_id,
        "filename": j.filename,
        "detail": j.detail,
        "document_type": j.document_type,
        "risk_level": j.risk_level,
        "error": j.error,
    })


@bp.get("/api/recents")
def api_recents():
    h = get_history()
    q = request.args.get("q", "").strip()
    matter_id = request.args.get("matter_id") or None
    if matter_id and h.owner_of_matter(matter_id) != _uid():
        abort(404)
    return jsonify({
        "counts": h.counts(matter_id=matter_id, user_id=(None if matter_id else _uid())),
        "documents": h.list_recent(
            limit=50, q=q, matter_id=matter_id,
            user_id=(None if matter_id else _uid()),
        ),
    })


@bp.get("/api/doc/<doc_id>")
def api_doc(doc_id: str):
    row = _own_doc_or_404(doc_id)
    lang = (request.args.get("lang") or "en").lower()
    if lang not in ("en", "hi", "kn"):
        lang = "en"
    a = doc_service().load_analysis(doc_id, language=lang) if row.get("status") == "ready" else None
    return jsonify({
        "meta": row,
        "analysis": a.model_dump(mode="json") if a else None,
        "language": lang,
    })


@bp.patch("/api/doc/<doc_id>")
def api_move_doc(doc_id: str):
    data = request.get_json(silent=True) or {}
    matter_id = (data.get("matter_id") or "").strip()
    if not matter_id:
        return jsonify({"error": "Missing matter_id"}), 400
    h = get_history()
    _own_doc_or_404(doc_id)
    if h.owner_of_matter(matter_id) != _uid():
        return jsonify({"error": "Matter not found"}), 404
    h.move_document(doc_id, matter_id)
    return jsonify({"doc_id": doc_id, "matter_id": matter_id})


@bp.delete("/api/doc/<doc_id>")
def api_delete(doc_id: str):
    _own_doc_or_404(doc_id)
    doc_service().delete(doc_id)
    return jsonify({"deleted": doc_id})


@bp.get("/api/doc/<doc_id>/file")
def api_doc_file(doc_id: str):
    """
    Serve the original uploaded file inline (for the embedded PDF viewer).
    PDFs only — DOCX/images can't render in PDF.js. For non-PDF formats we
    fall back to the absent-viewer state on the page.
    """
    row = _own_doc_or_404(doc_id)
    storage = get_settings().storage
    # Canonical name: <uploads_dir>/<doc_id><file_ext>
    candidate = storage.uploads_dir / f"{doc_id}{row['file_ext']}"
    if not candidate.exists():
        return jsonify({"error": "File missing on disk"}), 404
    mt = "application/pdf" if row["file_ext"] == ".pdf" else "application/octet-stream"
    return send_file(
        str(candidate),
        mimetype=mt,
        as_attachment=False,
        download_name=row["original_filename"],
        # Cache aggressively — the file content is immutable per doc_id
        max_age=86400,
    )


# =================================================================== CHAT

def _parse_reply_lang(data: dict) -> str:
    rl = (data.get("reply_lang") or "en").lower()
    return rl if rl in ("en", "hi", "kn") else "en"


@bp.post("/api/chat")
def api_chat():
    data = request.get_json(silent=True) or {}
    doc_id = data.get("doc_id")
    question = (data.get("question") or "").strip()
    deep = bool(data.get("deep"))
    reply_lang = _parse_reply_lang(data)
    if not doc_id or not question:
        return jsonify({"error": "Missing doc_id or question"}), 400
    if get_history().owner_of_doc(doc_id) != _uid():
        return jsonify({"error": "Unknown doc_id"}), 404
    result = get_chat().answer(doc_id, question, deep=deep, reply_lang=reply_lang)
    return jsonify(result.to_dict())


@bp.post("/api/chat/stream")
def api_chat_stream():
    data = request.get_json(silent=True) or {}
    doc_id = data.get("doc_id")
    question = (data.get("question") or "").strip()
    deep = bool(data.get("deep"))
    reply_lang = _parse_reply_lang(data)
    if not doc_id or not question:
        return jsonify({"error": "Missing doc_id or question"}), 400
    if get_history().owner_of_doc(doc_id) != _uid():
        return jsonify({"error": "Unknown doc_id"}), 404

    chat = get_chat()

    def _gen():
        loop = asyncio.new_event_loop()
        try:
            agen = chat.stream_answer(doc_id, question, deep=deep, reply_lang=reply_lang)
            while True:
                try:
                    event = loop.run_until_complete(agen.__anext__())
                except StopAsyncIteration:
                    break
                payload = json.dumps(event, ensure_ascii=False)
                yield f"data: {payload}\n\n"
        finally:
            loop.close()

    return Response(
        stream_with_context(_gen()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ================================================================ ELI15

@bp.post("/api/eli15")
def api_eli15():
    data = request.get_json(silent=True) or {}
    text = (data.get("text") or "").strip()
    if not text:
        return jsonify({"error": "Missing 'text'"}), 400
    if len(text) > 8000:
        text = text[:8000]
    llm = get_llm()
    rewritten = llm.complete(
        messages=[
            {"role": "system", "content": ELI15_SYSTEM},
            {"role": "user", "content": build_eli15_user_message(text)},
        ],
        max_tokens=1024,
        temperature=0.3,
    )
    return jsonify({"rewritten": rewritten})


# ============================================================== COMPARE

@bp.get("/matter/<matter_id>/compare")
def compare_page(matter_id: str):
    """Side-by-side comparison page. Query: ?a=<doc_a_id>&b=<doc_b_id>"""
    h = get_history()
    matter = _own_matter_or_404(matter_id)

    a_id = (request.args.get("a") or "").strip()
    b_id = (request.args.get("b") or "").strip()
    documents = h.list_recent(matter_id=matter_id, limit=200)
    documents = [d for d in documents if d.get("status") == "ready"]

    a_doc = h.get(a_id) if a_id else None
    b_doc = h.get(b_id) if b_id else None
    comparison = None
    error = None
    if a_doc and b_doc:
        cmp, err = doc_service().compare(a_id, b_id)
        comparison = cmp.model_dump(mode="json") if cmp else None
        error = err

    return render_template(
        "compare.html",
        matter=matter,
        documents=documents,
        a_doc=a_doc,
        b_doc=b_doc,
        comparison=comparison,
        error=error,
    )


@bp.post("/api/compare")
def api_compare():
    data = request.get_json(silent=True) or {}
    a_id = (data.get("doc_a_id") or "").strip()
    b_id = (data.get("doc_b_id") or "").strip()
    force = bool(data.get("force"))
    if not a_id or not b_id:
        return jsonify({"error": "Missing doc_a_id or doc_b_id"}), 400
    h = get_history()
    if h.owner_of_doc(a_id) != _uid() or h.owner_of_doc(b_id) != _uid():
        return jsonify({"error": "Document not found"}), 404
    cmp, err = doc_service().compare(a_id, b_id, force=force)
    if err:
        return jsonify({"error": err}), 400
    return jsonify(cmp.model_dump(mode="json"))


# =============================================================== REPORT

def _report_pdf_bytes(doc_id: str, row: Dict[str, Any], lang: str = "en"):
    """Build the report PDF for a doc. Returns (pdf_bytes, filename) or (None, None)."""
    from ..report.pdf_builder import build_report_pdf
    analysis = doc_service().load_analysis(doc_id, language=lang)
    if not analysis:
        return None, None
    pdf_bytes = build_report_pdf(
        analysis,
        title=row["original_filename"],
        document_type=row.get("document_type"),
        uploaded_at=row.get("uploaded_at"),
        pages=row.get("total_pages", 0),
        language=lang,
    )
    suffix = f" ({lang.upper()})" if lang != "en" else ""
    fname = Path(row["original_filename"]).stem + f" — Catalyst LegalAI{suffix}.pdf"
    return pdf_bytes, fname


@bp.get("/api/report.pdf/<doc_id>")
def api_report_pdf(doc_id: str):
    row = _own_doc_or_404(doc_id)
    if row.get("status") != "ready":
        return jsonify({
            "error": f"Document not ready (status={row.get('status')})."
        }), 409
    lang = (request.args.get("lang") or "en").lower()
    if lang not in ("en", "hi", "kn"):
        lang = "en"
    pdf_bytes, fname = _report_pdf_bytes(doc_id, row, lang)
    if not pdf_bytes:
        return jsonify({"error": "Analysis JSON missing"}), 404
    return send_file(
        _io.BytesIO(pdf_bytes),
        mimetype="application/pdf",
        as_attachment=True,
        download_name=fname,
    )


# ---------------------------------------------------------- view-only sharing

@bp.get("/api/share/report/<doc_id>")
def api_share_report_link(doc_id: str):
    """Mint a view-only share URL for a report the current user owns."""
    row = _own_doc_or_404(doc_id)
    if row.get("status") != "ready":
        return jsonify({"error": "Document not ready to share yet."}), 409
    token = _share_serializer().dumps({"t": "report", "id": doc_id})
    return jsonify({"url": url_for("api.share_report", token=token, _external=True)})


@bp.get("/share/report/<token>")
def share_report(token: str):
    """Public, login-free view of a shared report (streams the PDF inline)."""
    try:
        data = _share_serializer().loads(token, max_age=SHARE_MAX_AGE)
        if data.get("t") != "report":
            raise ValueError("wrong type")
        doc_id = data["id"]
    except Exception:
        abort(404)
    row = get_history().get(doc_id)
    if not row or row.get("status") != "ready":
        abort(404)
    pdf_bytes, fname = _report_pdf_bytes(doc_id, row, "en")
    if not pdf_bytes:
        abort(404)
    return send_file(
        _io.BytesIO(pdf_bytes),
        mimetype="application/pdf",
        as_attachment=False,
        download_name=fname,
    )


@bp.get("/api/share/doc/<aid>")
def api_share_doc_link(aid: str):
    """Mint a view-only share URL for a Document Builder draft the user owns."""
    from ..storage.artifacts import get_artifacts
    store = get_artifacts()
    if store.owner_of(aid) != _uid():
        abort(404)
    token = _share_serializer().dumps({"t": "doc", "id": aid})
    return jsonify({"url": url_for("api.share_doc", token=token, _external=True)})


@bp.get("/share/doc/<token>")
def share_doc(token: str):
    """Public, login-free view of a shared built document (PDF inline)."""
    from ..generation.export import to_pdf
    from ..generation.schema import GeneratedDocument
    from ..storage.artifacts import get_artifacts
    try:
        data = _share_serializer().loads(token, max_age=SHARE_MAX_AGE)
        if data.get("t") != "doc":
            raise ValueError("wrong type")
        aid = data["id"]
    except Exception:
        abort(404)
    row = get_artifacts().get(aid)
    if not row or row.get("kind") != "builder":
        abort(404)
    d = row.get("data") or {}
    doc = GeneratedDocument(
        doc_type=d.get("doc_type") or "Document",
        title=d.get("title") or "Document",
        body=d.get("body") or "",
        language=(d.get("language") or "en"),
    )
    stem = (doc.title or "document")
    return send_file(
        _io.BytesIO(to_pdf(doc)),
        mimetype="application/pdf",
        as_attachment=False,
        download_name=f"{stem}.pdf",
    )
