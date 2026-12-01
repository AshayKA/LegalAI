"""
Vision OCR — reads text from an image using the multimodal model.

This is the single OCR entry point for the whole app (document ingestion AND the
Image-to-Text feature), so quality fixes land everywhere at once. It is used in
preference to Tesseract because it handles photos, skew, handwriting and
Kannada/Hindi far better — and Tesseract is not installed in production.

Two real-world failure modes are defended against here:
  1. the model narrating its reasoning ("The user wants me to extract…")
  2. degenerating into a repetition loop on hard handwriting
     ("ಆಂಟಿದ ಆಂಟಿದ ಆಂಟಿದ …" repeated hundreds of times)
Both are detected and retried, and a degenerate result is reported rather than
being handed to the user as if it were real text.
"""
from __future__ import annotations

import base64
import logging
import re
from collections import Counter
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

# Two OCR passes must agree at least this much before we trust a hard (Indic /
# handwritten) page. Below this the model is almost certainly inventing text.
LOW_AGREEMENT = 0.60

OCR_PROMPT = (
    "You are an OCR engine. Transcribe ALL text visible in this image, exactly as it "
    "appears, including handwriting.\n"
    "RULES:\n"
    "- Keep the original language and script (English in Latin script, Kannada in Kannada "
    "script, Hindi in Devanagari). Never transliterate between scripts.\n"
    "- Preserve line breaks and paragraph structure.\n"
    "- Do NOT translate, summarise, correct, explain or comment.\n"
    "- Output ONLY the transcribed text. No preamble such as \"Here is the extracted "
    "text\", no notes about what you are doing, no markdown fences.\n"
    "- Never repeat a word or phrase over and over. If a passage is illegible, write "
    "[illegible] once instead of guessing repeatedly.\n"
    "- If a word is unclear, give your best guess wrapped in ⟦ ⟧ brackets. Use those "
    "brackets ONLY for genuinely uncertain words.\n"
    "- If the image contains no readable text at all, reply with exactly: NO_TEXT_FOUND"
)

_RETRY_PROMPT = OCR_PROMPT + (
    "\n\nIMPORTANT: A previous attempt failed by repeating the same word many times. "
    "Transcribe carefully line by line, and write [illegible] for anything you cannot "
    "read rather than repeating a guess."
)

# Preamble the model sometimes emits before the real transcription.
_PREAMBLE_RE = re.compile(
    r"^.{0,400}?(?:here(?:'s| is) the (?:extracted |transcribed )?text|"
    r"extracted text|transcription)\s*:\s*\n+",
    re.IGNORECASE | re.DOTALL,
)
_NARRATION_RE = re.compile(
    r"^\s*(?:the user (?:wants|has|is)|i (?:need|should|will|am going)|"
    r"okay,|let me|first,? i)\b.*?(?:\n\s*\n|$)",
    re.IGNORECASE | re.DOTALL,
)
_FENCE_RE = re.compile(r"^```[a-zA-Z]*\n|\n```\s*$")


def _strip_noise(text: str) -> str:
    """Remove model narration, preambles and code fences."""
    t = (text or "").strip()
    t = _FENCE_RE.sub("", t).strip()
    m = _PREAMBLE_RE.match(t)
    if m:
        t = t[m.end():].strip()
    else:
        # Only strip narration if what follows still has real content.
        m2 = _NARRATION_RE.match(t)
        if m2 and len(t) - m2.end() > 40:
            t = t[m2.end():].strip()
    return t


def is_degenerate(text: str) -> bool:
    """True if the output looks like a repetition loop rather than real text.

    Covers three observed failure shapes: one word dominating, a word repeated
    back-to-back, and — the common one on handwriting — a whole PHRASE cycling
    ("…ಚಟುವಟಿಕೆಗಳನ್ನು ಸಮರ್ಪಕವಾಗಿ ನಿರ್ವಹಿಸಲು," over and over).
    """
    tokens = (text or "").split()
    if len(tokens) < 25:
        return False
    # (a) one token dominates the whole output
    common, count = Counter(tokens).most_common(1)[0]
    if count / len(tokens) > 0.25 and count >= 12:
        return True
    # (b) the same token repeats many times back to back
    run = best = 1
    for i in range(1, len(tokens)):
        run = run + 1 if tokens[i] == tokens[i - 1] else 1
        best = max(best, run)
    if best >= 8:
        return True
    # (c) phrase-level loop: very little unique vocabulary for the length
    if len(tokens) >= 40 and len(set(tokens)) / len(tokens) < 0.35:
        return True
    # (d) a repeated 5-word phrase covering most of the text
    if len(tokens) >= 50:
        grams = Counter(tuple(tokens[i:i + 5]) for i in range(len(tokens) - 4))
        top, n = grams.most_common(1)[0]
        if n >= 5 and (n * 5) / len(tokens) > 0.3:
            return True
    return False


def _collapse_runs(text: str) -> str:
    """Tidy mild repetition (a word repeated 3+ times in a row -> once)."""
    return re.sub(r"\b(\S+)(?:\s+\1\b){2,}", r"\1", text or "")


MIN_OCR_LONG_EDGE = 1600      # below this, handwriting is often unreadable


def _prepare(data: bytes, mime: str) -> Tuple[bytes, str]:
    """Upscale small images before OCR.

    Low-resolution photos (e.g. a screenshot pasted into a deck, or an
    aggressively compressed chat image) are the single biggest cause of bad
    transcription — the model guesses instead of reading. Enlarging with a good
    resampling filter measurably improves character recognition.
    """
    try:
        import io
        from PIL import Image
        img = Image.open(io.BytesIO(data))
        long_edge = max(img.size)
        if long_edge >= MIN_OCR_LONG_EDGE:
            return data, mime
        scale = min(3.0, MIN_OCR_LONG_EDGE / max(1, long_edge))
        new = (int(img.width * scale), int(img.height * scale))
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        img = img.resize(new, Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        logger.info("Upscaled OCR image %s -> %s for legibility", (img.width, img.height), new)
        return buf.getvalue(), "image/png"
    except Exception:
        return data, mime


def _call(mime: str, data: bytes, prompt: str, temperature: float) -> str:
    from .llm import get_llm
    from ..config import get_settings
    url = f"data:{mime};base64," + base64.b64encode(data).decode()
    content = [
        {"type": "text", "text": prompt},
        {"type": "image_url", "image_url": {"url": url}},
    ]
    return get_llm().complete(
        [{"role": "user", "content": content}],
        max_tokens=get_settings().llm.max_tokens,
        temperature=temperature,
    ).strip()


def _indic_ratio(text: str) -> float:
    """Share of characters in Indic scripts (Kannada/Devanagari/Tamil/Telugu…)."""
    if not text:
        return 0.0
    # Indic combining marks aren't matched by isalpha(), so count every
    # non-space character in the denominator to keep the ratio within 0-1.
    n = sum(1 for c in text if 0x0900 <= ord(c) <= 0x0DFF)
    total = sum(1 for c in text if not c.isspace())
    return n / max(1, total)


def verify_consistency(data: bytes, mime: str, first: str) -> float:
    """Second opinion on a hard image: OCR again and measure agreement.

    Models can *hallucinate* fluent text for handwriting they cannot actually
    read — two passes then disagree wildly. Returns a 0-1 agreement score.
    """
    import difflib
    try:
        second = _strip_noise(_call(mime, data, OCR_PROMPT, 0.3))
    except Exception:
        return 1.0            # can't verify — don't block the user
    if not second:
        return 1.0
    return difflib.SequenceMatcher(None, first, second).ratio()


ESCALATION_MODEL = "gemini-2.5-pro"   # stronger reader for hard pages


def _call_model(model: str, mime: str, data: bytes, prompt: str,
                temperature: float = 0.0) -> str:
    """Call a specific model directly (used to escalate hard pages)."""
    import requests
    from ..config import get_settings
    s = get_settings()
    url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
           f"{model}:generateContent?key={s.llm.google_api_key}")
    body = {
        "contents": [{"parts": [
            {"text": prompt},
            {"inline_data": {"mime_type": mime, "data": base64.b64encode(data).decode()}},
        ]}],
        "generationConfig": {"temperature": temperature},
    }
    r = requests.post(url, json=body, timeout=240)
    j = r.json()
    if r.status_code != 200:
        raise RuntimeError(str(j.get("error", {}).get("message"))[:200])
    return "".join(p.get("text", "") for p in j["candidates"][0]["content"]["parts"]).strip()


def ocr_image_bytes(data: bytes, mime: str = "image/png",
                    verify: bool = True) -> Tuple[str, bool]:
    """OCR one image. Returns (text, ok). ok=False means the result was unusable
    (empty or a repetition loop) and should not be shown as real text."""
    data, mime = _prepare(data, mime)
    try:
        raw = _call(mime, data, OCR_PROMPT, 0.0)
    except Exception:
        logger.exception("Vision OCR call failed")
        return "", False

    text = _strip_noise(raw)
    if text.strip() == "NO_TEXT_FOUND":
        return "", False

    if is_degenerate(text):
        logger.warning("Vision OCR degenerated (repetition loop) — retrying")
        try:
            # A non-zero temperature helps break the greedy repetition loop.
            retry = _strip_noise(_call(mime, data, _RETRY_PROMPT, 0.35))
        except Exception:
            retry = ""
        if retry and not is_degenerate(retry) and retry.strip() != "NO_TEXT_FOUND":
            text = retry
        else:
            # Hard page (dense handwriting): escalate to the stronger model,
            # which handles these without looping.
            logger.warning("Still degenerate — escalating to %s", ESCALATION_MODEL)
            try:
                strong = _strip_noise(_call_model(ESCALATION_MODEL, mime, data, OCR_PROMPT, 0.0))
            except Exception:
                logger.exception("Escalation model failed")
                strong = ""
            if strong and not is_degenerate(strong) and strong.strip() != "NO_TEXT_FOUND":
                logger.info("Escalation to %s recovered the page", ESCALATION_MODEL)
                text = strong
                _LAST[0] = True          # harder page — advise the user to check
                return _collapse_runs(text).strip(), True
            logger.warning("Vision OCR unusable even after escalation — rejecting")
            return "", False

    text = _collapse_runs(text).strip()

    # Indic scripts (esp. handwriting) are where these models can hallucinate
    # fluent but invented text. Take a second reading; if the two disagree badly
    # we still return the text but mark it low-confidence so the UI can warn.
    if verify and text and _indic_ratio(text) > 0.3 and len(text) > 120:
        agreement = verify_consistency(data, mime, text)
        if agreement < LOW_AGREEMENT:
            logger.warning(
                "Vision OCR low confidence: two passes agreed only %.0f%%", agreement * 100)
            _LAST[0] = True
        else:
            _LAST[0] = False
    else:
        _LAST[0] = False
    return text, bool(text)


# Set by the most recent ocr_image_bytes() call in this thread-ish flow; read
# immediately after the call to decide whether to warn the user.
_LAST = [False]


def last_was_low_confidence() -> bool:
    return bool(_LAST[0])


def ocr_image_file(path, mime: Optional[str] = None) -> Tuple[str, bool]:
    from pathlib import Path
    p = Path(path)
    if not mime:
        mime = {
            ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
            ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp",
            ".tif": "image/tiff", ".tiff": "image/tiff", ".heic": "image/heic",
        }.get(p.suffix.lower(), "image/jpeg")
    return ocr_image_bytes(p.read_bytes(), mime)
