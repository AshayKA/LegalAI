"""
Voice to Document AI.

  GET  /voice-to-document          the recorder + editor page
  POST /api/voice/transcribe       audio (webm/wav/m4a/mp3/ogg) -> raw transcript
  POST /api/voice/enhance          { text, action, target_lang? } -> rewritten text
  GET/DELETE /api/voice/history    saved drafts

Transcription uses the multimodal model directly (browser webm/opus is accepted
as-is, so no server-side audio conversion is needed).
"""
from __future__ import annotations

import base64
import logging
import math
import re

import requests
from flask import (
    Blueprint, jsonify, redirect, render_template, request, url_for,
)

from ..auth import current_user, get_users
from ..config import get_settings
from ..core.llm import get_llm
from ..core.tokens import cost as token_cost, estimate as token_estimate
from ..core.usage import set_usage_kind, set_usage_user
from ..storage.artifacts import get_artifacts
from ..storage.wallet import charge_user, sufficient

logger = logging.getLogger(__name__)
voice_bp = Blueprint("voice", __name__)

_AUDIO_MIME = {
    ".webm": "audio/webm", ".ogg": "audio/ogg", ".oga": "audio/ogg",
    ".wav": "audio/wav", ".mp3": "audio/mp3", ".m4a": "audio/mp4",
    ".mp4": "audio/mp4", ".aac": "audio/aac", ".aiff": "audio/aiff",
    ".flac": "audio/flac",
}
_MAX_AUDIO_MB = 25

LANG_NAMES = {
    "auto": "the language spoken", "en": "English", "hi": "Hindi",
    "kn": "Kannada", "ta": "Tamil", "te": "Telugu", "ml": "Malayalam",
    "mr": "Marathi",
}

# One-click actions applied to a transcript.
ACTIONS = {
    "beautify": (
        "Clean up this dictated text into well-formed prose. Fix grammar, spelling, "
        "punctuation and paragraph breaks, and remove filler words (um, uh, you know) "
        "and false starts. Do NOT add, remove or change any facts, names, dates or "
        "amounts, and do not add commentary."),
    "improve": (
        "Improve the writing quality of this text — clearer, better structured and more "
        "professional — while keeping every fact, name, date and amount exactly the same."),
    "legal": (
        "Rewrite this text in formal legal English suitable for an Indian legal document, "
        "using precise legal terminology and proper clause structure. Keep all facts, "
        "names, dates and amounts exactly as given. Insert [square bracket] placeholders "
        "for any detail that is clearly missing."),
    "notice": (
        "Convert this into a complete, professionally formatted LEGAL NOTICE for the Indian "
        "context, with sender/recipient blocks, subject line, numbered paragraphs of facts, "
        "the demand, the notice period, and a closing. Use [placeholders] for missing details."),
    "affidavit": (
        "Convert this into a properly formatted AFFIDAVIT for the Indian context, with the "
        "deponent's details, numbered sworn paragraphs, and a verification clause. "
        "Use [placeholders] for missing details."),
    "agreement": (
        "Convert this into a complete, professionally formatted AGREEMENT for the Indian "
        "context, with a title, parties/preamble, numbered clauses covering the terms "
        "mentioned, and signature blocks. Use [placeholders] for missing details."),
    "email": (
        "Convert this into a clear, professional email with a subject line, greeting, "
        "well-structured body and sign-off. Keep all facts exactly as given."),
    "summarize": (
        "Summarise this text concisely: a short overview followed by the key points as "
        "bullets. Include any decisions, dates, amounts and action items mentioned."),
    "proofread": (
        "Proofread and correct this text — spelling, grammar, punctuation and consistency. "
        "Output only the corrected text; do not list the changes or add commentary."),
    "minutes": (
        "Convert this meeting recording transcript into formal Minutes of Meeting: a header "
        "(date/attendees if mentioned), a summary of the discussion, key decisions, and a "
        "table-style list of action items with owners where stated."),
    "translate": "",  # handled separately (needs a target language)
}

ENHANCE_SYSTEM = (
    "You are an expert legal and business writing assistant for the Indian context. "
    "You rewrite dictated text into polished documents. Output ONLY the resulting "
    "document text in Markdown — no preamble, no explanation, no code fences."
)


@voice_bp.before_request
def _require_login():
    u = current_user()
    if u:
        set_usage_user(u["id"])
        return None
    if request.path.startswith("/api/"):
        return jsonify({"error": "Authentication required"}), 401
    return redirect(url_for("auth.login_page", next=request.path))


@voice_bp.get("/voice-to-document")
def page():
    return render_template("voice.html", languages=LANG_NAMES,
                           max_audio_mb=_MAX_AUDIO_MB)


@voice_bp.post("/api/voice/transcribe")
def transcribe():
    f = request.files.get("audio")
    if not f or not f.filename:
        return jsonify({"error": "No audio received. Please record or upload a file."}), 400
    from pathlib import Path
    ext = Path(f.filename).suffix.lower()
    mime = _AUDIO_MIME.get(ext)
    if not mime:
        return jsonify({"error": "Unsupported audio format. Use WEBM, WAV, MP3, M4A or OGG."}), 400
    data = f.read()
    if not data:
        return jsonify({"error": "The recording was empty."}), 400
    if len(data) > _MAX_AUDIO_MB * 1024 * 1024:
        return jsonify({"error": f"Recording is too large (max {_MAX_AUDIO_MB} MB)."}), 400

    # Wallet: charged per started minute of audio.
    try:
        seconds = float(request.form.get("seconds") or 0)
    except (TypeError, ValueError):
        seconds = 0.0
    if seconds <= 0:                      # fall back to a size-based guess
        seconds = max(15.0, len(data) / 4000.0)
    cost = token_estimate("voice", seconds=seconds)
    user = current_user()
    if not sufficient(user, cost):
        return jsonify({
            "error": "insufficient_tokens",
            "message": f"This needs {cost} tokens; you have {get_users().balance(user)}. Please add credits.",
            "required": cost, "available": get_users().balance(user),
        }), 402

    spoken = (request.form.get("spoken_lang") or "auto").lower()
    if spoken == "auto" or spoken not in LANG_NAMES:
        lang_rule = (
            "Detect the language actually being spoken and transcribe it in that same "
            "language using its own native script. If English is spoken, write plain "
            "English in the Latin alphabet — never transliterate English words into "
            "Devanagari or any other script."
        )
    else:
        lang_rule = (
            f"The speaker is speaking {LANG_NAMES[spoken]}. Transcribe in "
            f"{LANG_NAMES[spoken]} using its native script."
        )
    # Optional transcription behaviours. All three are prompt-level, so they
    # change the output without a second model call or any extra charge.
    def _flag(name: str) -> bool:
        return (request.form.get(name) or "").lower() in ("1", "true", "yes", "on")

    extras = []
    if _flag("diarize"):
        extras.append(
            "Several people may be speaking. Label each turn with the speaker's name "
            "if it is said aloud, otherwise 'Speaker 1', 'Speaker 2' and so on, as "
            "'Name: what they said', each turn on its own line. Keep labels consistent.")
    if _flag("timestamps"):
        extras.append(
            "Begin each paragraph with its approximate start time in [mm:ss] form, "
            "based on where it falls in the recording.")
    if _flag("cleanup"):
        extras.append(
            "Remove filler words (um, uh, you know, like), stammers and false starts, "
            "and tidy the sentence flow. Never change or drop any fact, name, date, "
            "number or amount.")
    else:
        extras.append("Keep the wording exactly as spoken — do not tidy or rephrase it.")

    prompt = (
        f"Transcribe this audio accurately and completely. {lang_rule} "
        f"Write exactly what is said — do not translate, summarise, answer or add "
        f"anything. Use sensible punctuation and paragraph breaks. "
        + " ".join(extras) +
        f" Transcribe SPEECH ONLY. Never describe sounds, music, tones or background "
        f"noise, and never output bracketed descriptions such as '[sound of chime]' "
        f"or '[music playing]'. If no one is speaking, reply with an empty response."
    )
    set_usage_kind("voice")
    s = get_settings()
    url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
           f"{s.llm.azure_deployment}:generateContent?key={s.llm.google_api_key}")
    body = {"contents": [{"parts": [
        {"text": prompt},
        {"inline_data": {"mime_type": mime, "data": base64.b64encode(data).decode()}},
    ]}]}
    try:
        r = requests.post(url, json=body, timeout=180)
        j = r.json()
        if r.status_code != 200:
            msg = (j.get("error") or {}).get("message", "")
            logger.error("Voice transcription failed: %s", msg[:300])
            return jsonify({"error": "Could not transcribe that recording. Please try again."}), 502
        # A recording with no speech comes back as a candidate with NO "parts"
        # key at all (and a finishReason). Indexing straight into it raised
        # KeyError and surfaced as a 500 — silence is a normal thing for a user
        # to record, so it must read as "we couldn't hear anything", not a crash.
        cand = (j.get("candidates") or [{}])[0]
        parts = ((cand.get("content") or {}).get("parts")) or []
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
        reason = cand.get("finishReason") or ""
        if not text and reason and reason not in ("STOP", "MAX_TOKENS"):
            logger.info("Transcription returned no text (finishReason=%s)", reason)
        # The model occasionally DESCRIBES non-speech audio instead of staying
        # quiet — "[sound of chime]", "(music playing)". Handing that back as a
        # transcript is worse than saying we heard nothing, so treat a response
        # that is nothing but a bracketed description as no speech.
        if text and re.fullmatch(r"[\[(][^\])]{0,80}[\])][.\s]*", text.strip()):
            logger.info("Discarding non-speech description: %s", text[:60])
            text = ""
    except Exception:
        logger.exception("Voice transcription crashed")
        return jsonify({"error": "Could not transcribe that recording. Please try again."}), 500

    if not text:
        return jsonify({"error": "We couldn't hear any speech in that recording. "
                                 "Please move somewhere quieter and try again."}), 422

    bal = charge_user(user, cost, "voice", f"Voice transcription ({math.ceil(seconds / 60)} min)")
    return jsonify({"text": text, "tokens_used": cost, "balance": bal,
                    "minutes": math.ceil(seconds / 60)})


@voice_bp.post("/api/voice/enhance")
def enhance():
    data = request.get_json(silent=True) or {}
    text = (data.get("text") or "").strip()
    action = (data.get("action") or "beautify").strip()
    target = (data.get("target_lang") or "en").lower()
    if not text:
        return jsonify({"error": "There's no text to work with yet."}), 400
    if action not in ACTIONS:
        return jsonify({"error": "Unknown action."}), 400

    cost = token_cost("voice_enhance")
    user = current_user()
    if not sufficient(user, cost):
        return jsonify({
            "error": "insufficient_tokens",
            "message": f"This needs {cost} tokens; you have {get_users().balance(user)}. Please add credits.",
            "required": cost, "available": get_users().balance(user),
        }), 402

    if action == "translate":
        instruction = (
            f"Translate the following into {LANG_NAMES.get(target, 'English')}, preserving "
            f"structure, headings, lists, names, numbers and dates. Output only the translation.")
    else:
        instruction = ACTIONS[action]

    set_usage_kind("voice_enhance")
    try:
        out = get_llm().complete(
            [{"role": "system", "content": ENHANCE_SYSTEM},
             {"role": "user", "content": f"{instruction}\n\n---\n{text[:40000]}"}],
            max_tokens=get_settings().llm.max_tokens, temperature=0.2,
        ).strip()
    except Exception:
        logger.exception("Voice enhance failed")
        return jsonify({"error": "That didn't work. Please try again."}), 500

    bal = charge_user(user, cost, "voice_enhance", f"AI action: {action}")
    return jsonify({"text": out, "action": action, "tokens_used": cost, "balance": bal})


# ------------------------------------------------------------------ history

@voice_bp.post("/api/voice/history")
def history_save():
    data = request.get_json(silent=True) or {}
    title = (data.get("title") or "Voice note").strip()[:200]
    body = (data.get("body") or "").strip()
    if not body:
        return jsonify({"error": "Nothing to save."}), 400
    aid = get_artifacts().add(
        current_user()["id"], "voice", title, "Voice to document",
        {"title": title, "body": body},
    )
    return jsonify({"id": aid})


@voice_bp.get("/api/voice/history")
def history_list():
    return jsonify({"items": get_artifacts().list(current_user()["id"], kind="voice", limit=50)})


@voice_bp.get("/api/voice/history/<aid>")
def history_get(aid: str):
    store = get_artifacts()
    if store.owner_of(aid) != current_user()["id"]:
        return jsonify({"error": "Not found"}), 404
    row = store.get(aid)
    if not row or row.get("kind") != "voice":
        return jsonify({"error": "Not found"}), 404
    return jsonify(row)


@voice_bp.delete("/api/voice/history/<aid>")
def history_delete(aid: str):
    ok = get_artifacts().delete(aid, current_user()["id"])
    return (jsonify({"deleted": aid}) if ok else (jsonify({"error": "Not found"}), 404))
