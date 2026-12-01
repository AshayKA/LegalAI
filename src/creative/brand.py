"""
Brand profiles → a compiled BrandSpec the planner, layout and Brand Check share.

A profile is what the user maintains in Brand Kit (colours, disclaimers, outlets,
rules). Assets — logos and vehicle photos — are stored separately and joined in
here, so the spec always reflects the files that actually exist.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List

FORMATS: Dict[str, Dict[str, Any]] = {
    "ig_square":       {"label": "Instagram post",   "w": 1080, "h": 1080, "aspect": "1:1"},
    "ig_portrait":     {"label": "Portrait post",    "w": 1080, "h": 1350, "aspect": "4:5"},
    "story":           {"label": "Story / Reel",     "w": 1080, "h": 1920, "aspect": "9:16"},
    "whatsapp_status": {"label": "WhatsApp status",  "w": 1080, "h": 1920, "aspect": "9:16"},
    "landscape":       {"label": "Facebook / link",  "w": 1200, "h": 628,  "aspect": "16:9"},
    "web_banner":      {"label": "Website banner",   "w": 1920, "h": 640,  "aspect": "21:9"},
}

DEFAULT_COLORS = {"primary": "#5A32A3", "accent": "#FFD23F", "text": "#FFFFFF",
                  "panel": "#111827", "panel_text": "#FFFFFF"}

LOGO_MODES = ("auto", "both", "dealer_only", "oem_only", "none")

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def default_profile(name: str = "My brand") -> Dict[str, Any]:
    return {
        "name": name, "business": "", "oem": "", "logo_mode": "auto",
        "colors": dict(DEFAULT_COLORS), "tone": "",
        "words_to_avoid": [], "prohibited": [], "disclaimers": [], "outlets": [],
        "logo": {"dealer_position": "top-left", "min_width_pct": 18, "clear_space_pct": 2},
        "address_panel": True, "safe_margin_pct": 5,
    }


def clean_profile(data: Dict[str, Any]) -> Dict[str, Any]:
    """Validate and normalise user input into a stored profile."""
    p = default_profile()
    s = lambda v, n=120: str(v or "").strip()[:n]
    p["name"] = s(data.get("name"), 80) or "My brand"
    p["business"] = s(data.get("business"), 120)
    p["oem"] = s(data.get("oem"), 80)
    if data.get("logo_mode") in LOGO_MODES:
        p["logo_mode"] = data["logo_mode"]
    cols = data.get("colors") or {}
    for k, v in DEFAULT_COLORS.items():
        c = str(cols.get(k) or "").strip()
        p["colors"][k] = c.upper() if _HEX.match(c) else v
    p["tone"] = s(data.get("tone"), 200)
    lst = lambda v: [s(x, 160) for x in (v if isinstance(v, list) else str(v or "").split("\n")) if s(x)][:30]
    p["words_to_avoid"] = lst(data.get("words_to_avoid"))
    p["prohibited"] = lst(data.get("prohibited"))
    p["disclaimers"] = [
        {"text": s(d.get("text"), 400),
         "applies_to": d.get("applies_to") if d.get("applies_to") in ("offers", "all") else "offers"}
        for d in (data.get("disclaimers") or []) if isinstance(d, dict) and s(d.get("text"))][:6]
    outs = []
    for i, o in enumerate(data.get("outlets") or []):
        if not isinstance(o, dict) or not s(o.get("name")):
            continue
        outs.append({"id": s(o.get("id"), 24) or f"o{i + 1}", "name": s(o.get("name"), 80),
                     "address": s(o.get("address"), 160), "city": s(o.get("city"), 60),
                     "phone": s(o.get("phone"), 30), "whatsapp": s(o.get("whatsapp"), 30),
                     "website": s(o.get("website"), 80)})
    p["outlets"] = outs[:20]
    lg = data.get("logo") or {}
    p["logo"]["dealer_position"] = "top-right" if lg.get("dealer_position") == "top-right" else "top-left"
    p["logo"]["min_width_pct"] = max(8, min(35, int(lg.get("min_width_pct") or 18)))
    p["logo"]["clear_space_pct"] = max(0, min(8, int(lg.get("clear_space_pct") or 2)))
    p["address_panel"] = bool(data.get("address_panel", True))
    p["safe_margin_pct"] = max(3, min(10, int(data.get("safe_margin_pct") or 5)))
    return p


def compile_spec(profile: Dict[str, Any], assets: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Profile + uploaded assets → the spec every later stage reads."""
    p = clean_profile(profile)
    dealer = [a for a in assets if a["kind"] == "dealer_logo"]
    oem = [a for a in assets if a["kind"] == "oem_logo"]
    vehicles = [a for a in assets if a["kind"] == "vehicle"]
    mode = p["logo_mode"]
    if mode == "auto":   # use whatever has been uploaded, require nothing extra
        mode = ("both" if dealer and oem else "dealer_only" if dealer
                else "oem_only" if oem else "none")
        required = set()
    else:
        required = {"dealer_logo"} if mode in ("both", "dealer_only") else set()
        if mode in ("both", "oem_only"):
            required.add("oem_logo")
    c = p["colors"]
    warnings = []
    if not p["disclaimers"]:
        warnings.append("No disclaimer set — creatives that mention an offer will be flagged.")
    return {
        "name": p["name"], "business": p["business"], "oem": p["oem"],
        "logo_mode": mode, "required_logos": sorted(required),
        "colors": c,
        "palette": sorted({c["primary"], c["accent"], c["text"], c["panel"], c["panel_text"],
                           "#FFFFFF", "#111111", "#000000"}),
        "logo": p["logo"], "address_panel": p["address_panel"],
        "safe_margin_pct": p["safe_margin_pct"], "tone": p["tone"],
        "words_to_avoid": p["words_to_avoid"], "prohibited": p["prohibited"],
        "disclaimers": p["disclaimers"], "outlets": p["outlets"],
        "assets": {"dealer_logos": dealer, "oem_logos": oem, "vehicles": vehicles},
        "warnings": warnings,
    }


def spec_for_prompt(spec: Dict[str, Any]) -> str:
    bits = [f"Business: {spec['business'] or spec['name']}"]
    if spec["oem"]:
        bits.append(f"Brand/manufacturer: {spec['oem']}")
    if spec["tone"]:
        bits.append(f"Tone: {spec['tone']}")
    if spec["words_to_avoid"]:
        bits.append("Never use: " + ", ".join(spec["words_to_avoid"]))
    return "; ".join(bits)
