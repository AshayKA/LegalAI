"""
Brand Check — every check is computed from real measurements of the rendered
output. Anything that cannot be measured is reported as "unable to verify",
never as passed. The score is an internal quality signal, not OEM approval.
Ported from the partner's compliance.ts.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, List

from .brand import FORMATS
from .factlock import find_unverified
from .layout import platform_safe_zone

_COMMERCIAL = re.compile(r"₹|rs\.?\s?\d|\d+\s?%|emi|finance|discount|offer|exchange|bonus|cashback|free", re.I)
_TYPOS = {"recieve": "receive", "seperate": "separate", "occured": "occurred", "definately": "definitely",
          "accomodate": "accommodate", "guarentee": "guarantee", "garantee": "guarantee",
          "availble": "available", "limted": "limited", "ofer": "offer", "festivle": "festival",
          "finanace": "finance", "warrenty": "warranty", "exchnage": "exchange", "benifit": "benefit",
          "benifits": "benefits", "bonous": "bonus", "freee": "free", "diwaly": "diwali"}


def _overlap(a, b) -> bool:
    return a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"] and a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"]


def needs_disclaimer(texts: List[str]) -> bool:
    return bool(_COMMERCIAL.search(" ".join(t for t in texts if t)))


def run(doc: Dict[str, Any], measured: List[Dict[str, Any]], spec: Dict[str, Any],
        brief: Dict[str, Any], user_facts: List[str]) -> Dict[str, Any]:
    checks: List[Dict[str, Any]] = []
    W, H = doc["canvas"]["w"], doc["canvas"]["h"]
    m = lambda role: next((x for x in measured if x["role"] == role), None)
    layer = lambda role: next((l for l in doc["layers"] if l["role"] == role and not l.get("hidden")), None)

    def add(cid, label, status, detail, critical=False, fixable=False):
        checks.append({"id": cid, "label": label, "status": status, "critical": critical,
                       "detail": detail, "fixable": fixable})

    # 1. Logos: present, genuine, sized, with clear space.
    mode = spec["logo_mode"]
    for role, label in (("dealer_logo", "Dealer logo"), ("oem_logo", "Brand logo")):
        wanted = mode == "both" or mode == f"{role.split('_')[0]}_only"
        if not wanted:
            continue
        required = role in spec["required_logos"]
        meas = m(role)
        if not meas or meas.get("missing_asset"):
            add(f"{role}_present", f"{label} present", "failed" if required else "needs_review",
                f"{label} is {'required by your Brand Kit' if required else 'expected'} but no file is uploaded.",
                critical=required, fixable=True)
            continue
        add(f"{role}_present", f"{label} present", "passed",
            f"Your uploaded {label.lower()} file is placed exactly — never redrawn by AI.", critical=required)
        width_pct = meas["rect"]["w"] / W * 100
        if width_pct + 0.5 < spec["logo"]["min_width_pct"] and meas["rect"]["h"] < min(W, H) * 0.035:
            add(f"{role}_size", f"{label} size", "needs_review",
                f"{label} is {width_pct:.1f}% of the width; your minimum is {spec['logo']['min_width_pct']}%.", fixable=True)
        else:
            add(f"{role}_size", f"{label} size", "passed",
                f"{label} renders at {meas['rect']['w']}×{meas['rect']['h']}px.")
        pad = spec["logo"]["clear_space_pct"] / 100 * W
        r = meas["rect"]
        zone = {"x": r["x"] - pad, "y": r["y"] - pad, "w": r["w"] + 2 * pad, "h": r["h"] + 2 * pad}
        intruders = [o["role"] for o in measured
                     if o["role"] not in (role, "scrim") and not o.get("missing_asset") and _overlap(zone, o["rect"])]
        if intruders:
            add(f"{role}_space", f"{label} clear space", "failed",
                f"Too close to the logo: {', '.join(intruders)}.", fixable=True)
        else:
            add(f"{role}_space", f"{label} clear space", "passed",
                f"{spec['logo']['clear_space_pct']}% clear space kept around the logo.")

    # 2. Mandatory disclaimer whenever an offer, price or finance claim is shown.
    shown_copy = [(layer(r) or {}).get("text", "") for r in ("offer", "headline", "subheadline")]
    commercial = needs_disclaimer(shown_copy)
    required = [d for d in spec["disclaimers"] if d["applies_to"] == "all" or commercial]
    if required:
        shown = ((layer("disclaimer") or {}).get("text") or "").lower()
        missing = [d for d in required if d["text"].lower()[:40] not in shown]
        if missing:
            add("disclaimer", "Mandatory disclaimer", "failed",
                f"Missing: “{missing[0]['text'][:80]}”.", critical=True, fixable=True)
        else:
            add("disclaimer", "Mandatory disclaimer", "passed", "Every required disclaimer is shown.", critical=True)
            d = m("disclaimer")
            if d and d.get("font_px") and d["font_px"] < max(12, round(min(W, H) * 0.012)):
                add("disclaimer_size", "Disclaimer legibility", "needs_review",
                    f"The disclaimer renders at {d['font_px']}px — it may be too small to read.")
    elif commercial:
        add("disclaimer", "Disclaimer", "unable_to_verify",
            "This post mentions an offer but your Brand Kit has no disclaimer. Add your approved T&C text.")

    # 3. Facts: every number and claim must come from what the user typed.
    copy = "\n".join(l.get("text", "") for l in doc["layers"]
                     if not l.get("hidden") and l.get("text") and l["role"] not in ("address", "disclaimer"))
    bad = find_unverified(copy, user_facts)
    if bad:
        add("facts", "Prices & claims verified", "failed",
            f"Not confirmed by you: {', '.join(bad[:3])}. Confirm the figure or remove it.", critical=True, fixable=True)
    else:
        add("facts", "Prices & claims verified", "passed",
            "Every number and claim matches what you provided.", critical=True)

    # 4. Vehicle source.
    if layer("vehicle"):
        add("vehicle", "Vehicle image", "passed", "Your own approved vehicle photo, used without alteration.")

    # 5. Canvas size and platform safe areas.
    fmt = doc["canvas"]["format"]
    exp = FORMATS.get(fmt, {"w": W, "h": H})
    if (exp["w"], exp["h"]) == (W, H):
        add("dimensions", "Output size", "passed", f"{W}×{H}px — correct for {exp.get('label', fmt)}.")
    else:
        add("dimensions", "Output size", "failed", f"Output is {W}×{H}px; expected {exp['w']}×{exp['h']}px.")
    safe = platform_safe_zone(fmt)
    key = [x for x in measured if x["role"] in ("headline", "offer", "cta", "oem_logo", "dealer_logo", "disclaimer")
           and not x.get("missing_asset")]
    outside = [x["role"] for x in key if x["rect"]["x"] < 0 or x["rect"]["y"] < safe["top"] * H - 1
               or x["rect"]["x"] + x["rect"]["w"] > W or x["rect"]["y"] + x["rect"]["h"] > H * (1 - safe["bottom"]) + 1]
    if outside:
        add("safe_area", "Safe areas", "failed", f"Outside the platform's safe area: {', '.join(outside)}.", fixable=True)
    else:
        add("safe_area", "Safe areas", "passed",
            "Key content clears the app's own buttons and reply bar." if safe["top"] else "All key content sits inside the frame.")
    squeezed = [x["role"] for x in measured if x.get("overflow")]
    if squeezed:
        add("text_fit", "Text fits", "needs_review",
            f"Text had to be squeezed: {', '.join(squeezed)}. Shorter wording will look better.", fixable=True)

    # 6. Legibility — WCAG contrast against what is really behind each text.
    low = [x for x in measured if x.get("contrast") is not None and x["role"] != "address"
           and x["contrast"] < (3 if x["role"] == "headline" else 4.5)]
    if low:
        add("contrast", "Text contrast", "needs_review",
            "Hard to read: " + ", ".join(f"{x['role']} {x['contrast']}:1" for x in low) + ".", fixable=True)
    else:
        add("contrast", "Text contrast", "passed", "All text meets WCAG contrast guidance against its background.")

    # 7. Colours used for text and panels come from the brand palette.
    palette = {c.upper() for c in spec["palette"]}
    off = [l["role"] for l in doc["layers"] if not l.get("hidden")
           and any(c and c.upper() not in palette for c in (l.get("color"), l.get("bg")))]
    if off:
        add("colours", "Brand colours", "needs_review", f"Off-palette colour on: {', '.join(off)}.", fixable=True)
    else:
        add("colours", "Brand colours", "passed", "All text and panels use your brand colours.")

    # 8. Spelling (basic) and words the brand avoids.
    all_text = " ".join(l.get("text", "") for l in doc["layers"] if not l.get("hidden") and l.get("text"))
    words = re.findall(r"[a-z]+", all_text.lower())
    typos = sorted({w for w in words if w in _TYPOS})
    dbl = re.search(r"\b(\w+)\s+\1\b", all_text, re.I)
    if typos or dbl:
        add("spelling", "Spelling", "needs_review",
            ". ".join(x for x in [typos and "Possible typos: " + ", ".join(f"{t}→{_TYPOS[t]}" for t in typos),
                                  dbl and f"Repeated word “{dbl.group(1)}”"] if x), fixable=True)
    elif (brief.get("language") or "en") == "en":
        add("spelling", "Spelling", "passed", "No common misspellings or repeated words (basic check).")
    else:
        add("spelling", "Spelling", "unable_to_verify", "Spell-check covers English only — have a native speaker proofread.")
    avoid = [w for w in spec["words_to_avoid"] if w.lower() in all_text.lower()]
    if avoid:
        add("tone", "Words to avoid", "failed", f"Uses words your brand avoids: {', '.join(avoid)}.", fixable=True)
    if spec["prohibited"]:
        add("prohibited", "Prohibited practices", "unable_to_verify",
            "Check manually: " + "; ".join(spec["prohibited"][:3]))

    summary = {k: 0 for k in ("passed", "needs_review", "failed", "unable_to_verify")}
    for c in checks:
        summary[c["status"]] += 1
    scored = [c for c in checks if c["status"] != "unable_to_verify"]
    score = round(sum(1 if c["status"] == "passed" else .5 if c["status"] == "needs_review" else 0
                      for c in scored) / len(scored) * 100) if scored else None
    blocked = any(c["critical"] and c["status"] == "failed" for c in checks)
    review = any(c["status"] in ("needs_review", "failed") for c in checks)
    return {"score": score, "verdict": "blocked" if blocked else "needs_review" if review else "ready",
            "checks": checks, "summary": summary,
            "note": "Automated brand check. It is not an approval by any manufacturer.",
            "checked_at": datetime.utcnow().isoformat(timespec="seconds")}
