"""
Fact Lock — a deterministic guard against invented commercial claims.

Any price, percentage, number, finance / warranty / "free" claim in generated
copy must be traceable to text the user actually typed. Anything else is
removed before rendering and turned into a question, so the model can never
put a discount or an EMI on a creative that nobody approved.
"""
from __future__ import annotations

import re
from typing import Iterable, List, Tuple

_CLAIM_PATTERNS = [
    re.compile(r"(?:₹|rs\.?|inr)\s?[\d,]+(?:\.\d+)?\s?(?:lakh|lakhs|l|k|cr|crore)?\*?", re.I),
    re.compile(r"\b[\d,]+(?:\.\d+)?\s?(?:lakh|lakhs|crore|cr)\b", re.I),
    re.compile(r"\b\d+(?:\.\d+)?\s?%"),
    re.compile(r"\b\d+(?:\.\d+)?\s?(?:km|kmpl|km/l|years?|yrs?|months?|kms?)\b", re.I),
    re.compile(r"\b(?:emi|downpayment|down payment|interest|roi|apr)\b[^.,\n]{0,24}\d[\d,.]*", re.I),
    re.compile(r"\b\d[\d,]{2,}\b"),          # any other bare number of 3+ digits
]
_SOFT_CLAIMS = re.compile(
    r"\b(free|warranty|guaranteed?|lowest|best price|cheapest|no\.?\s?1|number one|"
    r"zero down|0% interest|cashback|bonus|complimentary)\b", re.I)


def _norm(s: str) -> str:
    s = s.lower()
    s = re.sub(r"rs\.?|inr", "₹", s)
    s = re.sub(r"[,\s*]", "", s)
    s = re.sub(r"lakhs?|l\b", "lakh", s)
    s = re.sub(r"yrs?|years", "year", s)
    return s.replace("kms", "km")


def extract_claims(text: str) -> List[str]:
    found: List[str] = []
    for rx in _CLAIM_PATTERNS:
        for m in rx.finditer(text or ""):
            v = m.group(0).strip()
            if v and v not in found:
                found.append(v)
    for m in _SOFT_CLAIMS.finditer(text or ""):
        v = m.group(0).strip()
        if v and v not in found:
            found.append(v)
    # Drop shorter numeric matches fully contained in a longer one.
    return [c for c in found
            if not any(o != c and c in o and re.search(r"\d", c) for o in found)]


_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _numbers(text: str) -> set:
    """Whole numbers in a text, commas removed: '₹50,000 till 31 Oct' -> {50000, 31}."""
    return {m.group(0).replace(",", "").rstrip(".") for m in _NUM.finditer(text or "")}


def find_unverified(text: str, facts: Iterable[str]) -> List[str]:
    """Claims in `text` the user never stated.

    A numeric claim passes only if the exact phrase appears in what the user
    typed, or EVERY number in it appears there as a whole number. Matching bare
    digits anywhere (the original approach) let "0% interest" and "5 year
    warranty" through because "0" and "5" occur inside "50,000".
    """
    facts = list(facts)
    source = _norm(" \n ".join(facts))
    raw = " ".join(facts).lower()
    known = _numbers(" ".join(facts))
    out = []
    for c in extract_claims(text):
        if re.search(r"\d", c):
            if _norm(c) in source:
                continue
            nums = _numbers(c)
            words = re.sub(r"[\d,.%₹*\s]|rs\.?|inr", " ", c.lower()).split()
            # numbers must all be known, and any qualifier ("interest", "year")
            # must also have been said — "5" alone does not license "5 year".
            if nums and nums <= known and all(w in raw for w in words):
                continue
            out.append(c)
        elif c.lower() not in raw:
            out.append(c)
    return out


def scrub(text: str, facts: Iterable[str]) -> Tuple[str, List[str]]:
    """Remove unverified claims from copy; returns (clean text, what was removed)."""
    bad = find_unverified(text or "", facts)
    out = text or ""
    for b in bad:
        out = out.replace(b, "")
    out = re.sub(r"\s{2,}", " ", out)
    out = re.sub(r"\s+([,.!])", r"\1", out)
    out = re.sub(r"^[\s,.:–-]+|[\s,:–-]+$", "", out).strip()
    return out, bad
