"""
Creative director: plain-language request → a structured brief.

An LLM writes the copy when available; a deterministic parser is the fallback,
so planning never fails outright. Whichever path wrote it, Fact Lock then
scrubs every copy field — the model can suggest a headline, but it can never
put a price, discount or EMI on a creative that the user didn't state.
Disclaimers are copied verbatim from the Brand Kit, never written by the model.
Ported from the partner's planner.ts.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

from .brand import FORMATS, spec_for_prompt
from .compliance import needs_disclaimer
from .factlock import extract_claims, scrub

logger = logging.getLogger(__name__)

LANGS = {"en": "English", "kn": "Kannada", "hi": "Hindi", "ml": "Malayalam", "ta": "Tamil", "te": "Telugu"}
PRESETS = ("classic", "offer_top", "minimal", "bold")

_OCCASIONS = [
    (r"\bonam\b", "Onam"), (r"\bvishu\b", "Vishu"), (r"\b(diwali|deepavali)\b", "Diwali"),
    (r"\b(christmas|xmas)\b", "Christmas"), (r"\bnew year\b", "New Year"), (r"\beid\b", "Eid"),
    (r"\bpongal\b", "Pongal"), (r"\bugadi\b", "Ugadi"), (r"\b(navaratri|dussehra|dasara)\b", "Dasara"),
    (r"\bindependence day\b", "Independence Day"), (r"\bmonsoon\b", "Monsoon"),
    (r"\b(festive|festival)\b", "Festive Season"),
]
_FORMAT_WORDS = [
    (r"whats\s?app\s?status", "whatsapp_status"), (r"\bstor(y|ies)\b|\breel\b", "story"),
    (r"\bportrait\b|4:5", "ig_portrait"), (r"\bsquare\b|instagram post|1:1", "ig_square"),
    (r"\blandscape\b|facebook post|link post", "landscape"), (r"\bbanner\b|website", "web_banner"),
]

DIRECTOR_PROMPT = """You are the creative director of a marketing studio for Indian businesses,
especially car dealerships. Turn the request into a short, punchy social media brief.

STRICT RULES
- Never invent prices, discounts, EMI, finance terms, specifications, mileage, warranty,
  awards, rankings or legal text. Use ONLY figures and offers that appear in the request,
  copied exactly. If an offer is implied but no figure is given, leave "offer" empty and
  add a question asking for it.
- Write all copy in {lang}. Keep numbers as 0-9 digits and keep brand and model names
  in their usual spelling.
- Headline max 7 words. Subheadline max 12 words. CTA max 4 words. No hashtags, no emojis.
- visual_direction describes ONLY the background scene: setting, light, mood, decor.
  Never mention text, logos or the car itself.

Return ONLY this JSON:
{{"headline":"","subheadline":"","offer":"","cta":"","visual_direction":"","occasion":null,
 "objective":"","layout_preset":"classic|offer_top|minimal|bold",
 "questions":[{{"field":"","question":""}}]}}"""


def detect_format(text: str) -> Optional[str]:
    for rx, f in _FORMAT_WORDS:
        if re.search(rx, text, re.I):
            return f
    return None


def _occasion(text: str) -> Optional[str]:
    for rx, name in _OCCASIONS:
        if re.search(rx, text, re.I):
            return name
    return None


def _quoted(text: str) -> Optional[str]:
    m = re.search(r"[\"“”']([^\"“”']{3,90})[\"“”']", text)
    return m.group(1).strip() if m else None


def _offer_phrase(text: str) -> str:
    """Keep the user's own clause around a figure, e.g. '₹50,000 exchange bonus'."""
    claims = [c for c in extract_claims(text) if re.search(r"\d", c)]
    if not claims:
        return ""
    parts = re.split(r"(?<=[.!?\n])\s|,(?!\d)|;", text)
    s = next((p for p in parts if claims[0] in p), claims[0])
    i = s.find(claims[0])
    lead = " ".join(s[:i].split()[-2:])
    if lead.split()[-1:] and re.fullmatch(r"(highlight|mention|include|show|with|and|plus|also|our|the|a|an|for)",
                                          lead.split()[-1], re.I):
        lead = ""
    s = (lead + " " if lead else "") + s[i:]
    s = re.sub(r"\s+and\s+(?!.*\d).*$", "", s, flags=re.I)
    s = re.sub(r"\s+(on|for|in) (our|the) .*$", "", s, flags=re.I)
    return s.strip().rstrip(".")[:70]


def _title(s: str) -> str:
    small = {"a", "an", "the", "and", "or", "in", "on", "at", "to", "for", "of", "with", "is"}
    return " ".join(w if i and w.lower() in small else w[:1].upper() + w[1:]
                    for i, w in enumerate(s.split()))


def heuristic_brief(msg: str, spec: Dict[str, Any], vehicle: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    occ = _occasion(msg)
    model = (vehicle or {}).get("label", "")
    launch = re.search(r"\blaunch|all[-\s]new|introducing\b", msg, re.I)
    service = re.search(r"\bservice|maintenance|camp\b", msg, re.I)
    test_drive = re.search(r"test[-\s]?drive", msg, re.I)
    biz = spec["business"] or spec["name"]
    head = _quoted(msg) or (
        f"The All-New {model} Is Here" if launch and model else "Something New Has Arrived" if launch
        else f"Celebrate {occ} in Style" if occ and occ != "Festive Season"
        else "Celebrate the Season in Style" if occ
        else "Care Your Car Deserves" if service
        else f"Feel the {model} Difference" if test_drive and model
        else "Drive Home Something Special")
    sub = (f"Book your test drive at {biz} today" if test_drive
           else f"Experience the {model} at {biz}" if model else f"Visit {biz} today")
    cta = ("Book a Test Drive" if test_drive else "Book Service" if service
           else "Call Now" if re.search(r"\bcall\b", msg, re.I) else "Visit Showroom")
    premium = re.search(r"premium|luxur|elegant", msg, re.I)
    visual = "; ".join(x for x in [
        "premium, elegant, cinematic lighting" if premium else "clean, modern, inviting",
        f"{occ} atmosphere with tasteful, culturally appropriate decor" if occ else "",
        "night-time ambience" if re.search(r"night", msg, re.I) else "",
        "modern showroom interior" if re.search(r"showroom", msg, re.I) else ""] if x)
    return {"headline": _title(head), "subheadline": sub, "offer": _offer_phrase(msg), "cta": cta,
            "visual_direction": visual, "occasion": occ,
            "objective": "Drive enquiries" if _offer_phrase(msg) else "Brand awareness",
            "layout_preset": "offer_top" if re.search(r"offer.*top|top.*offer", msg, re.I) else "classic"}


def plan(message: str, spec: Dict[str, Any], *, fmt: Optional[str] = None, language: str = "en",
         vehicle: Optional[Dict[str, Any]] = None, preset: Optional[str] = None,
         history: Optional[List[str]] = None) -> Dict[str, Any]:
    facts = [*(history or []), message]
    language = language if language in LANGS else "en"
    notes: List[str] = []
    questions: List[Dict[str, str]] = []
    brief = heuristic_brief(message, spec, vehicle)
    used_ai = False
    try:
        from ..core.llm import get_llm
        data = get_llm().complete_json(
            [{"role": "system", "content": DIRECTOR_PROMPT.format(lang=LANGS[language])},
             {"role": "user", "content": f"{spec_for_prompt(spec)}\n"
                                         f"Vehicle in the photo: {(vehicle or {}).get('label') or 'none'}\n"
                                         f"Request: {message}"}],
            max_tokens=1200, temperature=0.4)
        for k in ("headline", "subheadline", "offer", "cta", "visual_direction", "objective"):
            if isinstance(data.get(k), str) and (data[k].strip() or k in ("offer", "subheadline")):
                brief[k] = data[k].strip()
        if data.get("occasion"):
            brief["occasion"] = str(data["occasion"])
        if data.get("layout_preset") in PRESETS:
            brief["layout_preset"] = data["layout_preset"]
        questions += [q for q in (data.get("questions") or [])
                      if isinstance(q, dict) and q.get("question")][:2]
        used_ai = True
    except Exception:
        logger.warning("Creative director LLM unavailable — using the template brief", exc_info=True)
        notes.append("AI copywriting was unavailable, so a standard template was used.")
        if language != "en":
            notes.append("Copy is in English because AI translation was unavailable.")
            language = "en"

    # Fact Lock on every copy field, whoever wrote it.
    removed: List[str] = []
    for f in ("headline", "subheadline", "offer", "cta"):
        brief[f], gone = scrub(brief.get(f, ""), facts)
        removed += gone
    removed = list(dict.fromkeys(removed))
    if removed:
        questions.append({"field": "claims",
                          "question": f"I removed details you didn't confirm ({', '.join(removed)}). "
                                      f"Tell me the exact figures if you want them shown."})
    if re.search(r"\boffer|discount|deal|price|emi|finance|exchange|bonus|cashback\b", message, re.I) \
            and not brief["offer"]:
        questions.append({"field": "offer", "question": "What exactly is the offer? Share the amount and "
                                                         "validity, e.g. “₹40,000 exchange bonus till 31 Oct”. "
                                                         "I won’t make one up."})
    # Disclaimers: verbatim from the Brand Kit, never model-written.
    commercial = needs_disclaimer([brief["offer"], brief["headline"], brief["subheadline"]])
    disc = [d["text"] for d in spec["disclaimers"] if d["applies_to"] == "all" or commercial]
    brief["disclaimer"] = " ".join(disc)
    if commercial and not disc:
        notes.append("This post mentions an offer but your Brand Kit has no disclaimer. Add your approved T&C text.")
    if preset in PRESETS:
        brief["layout_preset"] = preset
    brief["format"] = fmt if fmt in FORMATS else detect_format(message) or "ig_square"
    brief["language"] = language
    brief["removed_claims"] = removed
    brief["scene_prompt"] = scene_prompt(brief, spec, bool(vehicle))
    if vehicle is None and re.search(r"\b(suv|car|vehicle|sedan|hatchback|model)\b", message, re.I):
        notes.append("No vehicle photo chosen — the design leaves the car out. Add one in Brand Kit for an exact model.")
    # Dedupe questions by field
    seen, qs = set(), []
    for q in questions:
        if q.get("field") not in seen:
            seen.add(q.get("field"))
            qs.append({"field": str(q.get("field", "")), "question": str(q["question"])[:240]})
    return {"brief": brief, "questions": qs, "notes": notes, "used_ai": used_ai, "facts": facts}


# The model drifts to generic Western "festive" imagery unless the occasion is
# spelled out — a Diwali request came back as a European Christmas market.
OCCASION_DECOR = {
    "Diwali": "an Indian Diwali night: glowing clay diyas, marigold garlands, a rangoli, warm golden lamp light, soft fireworks bokeh",
    "Onam": "Kerala Onam: a pookalam flower carpet, banana leaves, nilavilakku lamps, warm golden daylight",
    "Vishu": "Kerala Vishu: golden konna (cassia) flowers, a brass uruli, soft morning light",
    "Christmas": "Christmas: warm fairy lights, a decorated tree, gentle evening glow",
    "New Year": "New Year's Eve: celebratory fireworks bokeh over a city skyline at night",
    "Eid": "Eid: a crescent moon, glowing lanterns, elegant evening ambience",
    "Pongal": "Tamil Pongal: sugarcane stalks, a kolam, decorated clay pots, harvest sunlight",
    "Ugadi": "Ugadi: mango-leaf torans, fresh flowers, bright spring morning light",
    "Dasara": "Indian Dasara/Navaratri: marigold garlands, festive lights, rich warm colours",
    "Independence Day": "Indian Independence Day: subtle saffron, white and green accents, clear sky",
    "Monsoon": "the Indian monsoon: soft rain, a wet reflective road, lush green surroundings",
    "Festive Season": "the Indian festive season: warm lights and marigold accents",
}


def scene_prompt(b: Dict[str, Any], spec: Dict[str, Any], has_vehicle: bool) -> str:
    landscape = b.get("format") in ("landscape", "web_banner")
    c = spec["colors"]
    occ = OCCASION_DECOR.get(b.get("occasion") or "")
    return " ".join(x for x in [
        "Photorealistic advertising background plate for a social media creative, set in India.",
        f"The scene must clearly show {occ}." if occ else "",
        f"Style: {b['visual_direction']}." if b.get("visual_direction") else "",
        f"Colour mood inspired by {c['primary']} with accents of {c['accent']}.",
        "Leave the left half calm and uncluttered for text." if landscape
        else "Leave the top third calm and uncluttered for headline text.",
        ("Keep the right half open with a visible ground plane where a car will be placed later." if landscape
         else "Keep the centre and lower-middle open with a visible ground plane where a car will be placed later.")
        if has_vehicle else "",
        "Absolutely no text, letters, numbers, logos, emblems, watermarks, signage, licence plates or "
        "vehicles in the image. No identifiable faces.",
        f"Avoid: {'; '.join(spec['prohibited'])}." if spec["prohibited"] else "",
    ] if x)


def edit_prompt(instruction: str) -> str:
    return (f"Edit this advertising background plate: {instruction}. Preserve the overall composition and "
            f"the empty areas reserved for text and the vehicle. Do not add any text, letters, numbers, "
            f"logos or vehicles.")
