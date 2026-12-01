"""
Document language detection.

Combines two signals — fast and cheap, no LLM call:
  1. Unicode-block heuristic: count Devanagari (Hindi) and Kannada code points.
     If either dominates by a clear margin, return that language directly.
  2. Fallback: `langdetect` (langdetect-py port of Google's language-detection).
     We seed its RNG so detection is deterministic across runs.

Returns ISO 639-1 codes for the languages we care about:
  - "en" English
  - "hi" Hindi
  - "kn" Kannada
  - "und" undetermined / not one of our supported languages
"""
from __future__ import annotations

import logging
from typing import Literal

logger = logging.getLogger(__name__)

LangCode = Literal["en", "hi", "kn", "und"]

# Unicode block ranges
_HI_RANGES = ((0x0900, 0x097F),)  # Devanagari
_KN_RANGES = ((0x0C80, 0x0CFF),)  # Kannada


def _count_in_ranges(text: str, ranges) -> int:
    n = 0
    for ch in text:
        cp = ord(ch)
        for lo, hi in ranges:
            if lo <= cp <= hi:
                n += 1
                break
    return n


def detect_language(text: str, sample_chars: int = 4000) -> LangCode:
    """
    Detect the dominant language of `text`. Looks at the first sample_chars
    chars only for speed (a 20-page contract is typically homogeneous).
    """
    if not text or not text.strip():
        return "und"
    sample = text[:sample_chars]

    # Strip ASCII and whitespace to compute non-Latin density
    non_ws = sum(1 for c in sample if not c.isspace())
    if non_ws < 20:
        return "und"

    hi = _count_in_ranges(sample, _HI_RANGES)
    kn = _count_in_ranges(sample, _KN_RANGES)
    # If either Indic script has >10% of non-whitespace chars, it dominates.
    if hi > non_ws * 0.10 and hi > kn:
        return "hi"
    if kn > non_ws * 0.10 and kn > hi:
        return "kn"

    # Otherwise defer to langdetect — covers English vs other Latin-script langs.
    try:
        from langdetect import detect, DetectorFactory
        DetectorFactory.seed = 0
        code = detect(sample).lower()
    except Exception as e:
        logger.debug("langdetect failed: %s", e)
        return "und"

    if code.startswith("en"):
        return "en"
    if code.startswith("hi"):
        return "hi"
    if code.startswith("kn"):
        return "kn"
    return "und"


LANGUAGE_NAMES = {
    "en":  "English",
    "hi":  "Hindi",
    "kn":  "Kannada",
    "und": "Unknown",
}


# Languages the UI offers for output / chat reply.
SUPPORTED_OUTPUT_LANGS = ("en", "hi", "kn")


def lang_label(code: str) -> str:
    return LANGUAGE_NAMES.get(code, code or "Unknown")
