"""
Deterministic layout engine: brief + brand spec → a layer document.

Boxes are fractions of the canvas, so the same document re-renders at any size.
Logos, text, offers, disclaimers and the address panel are always placed here —
never drawn by the image model. Ported from the partner's layout.ts.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from .brand import FORMATS


def canvas_for(fmt: str) -> Dict[str, int]:
    f = FORMATS.get(fmt) or FORMATS["ig_square"]
    return {"w": f["w"], "h": f["h"]}


def aspect_for(w: int, h: int) -> str:
    """Nearest aspect ratio the image model accepts."""
    r = w / h
    opts = [("1:1", 1), ("4:5", .8), ("3:4", .75), ("9:16", .5625), ("16:9", 1.778),
            ("3:2", 1.5), ("2:3", .667), ("21:9", 2.333), ("5:4", 1.25), ("4:3", 1.333)]
    return min(opts, key=lambda o: abs(math.log(o[1] / r)))[0]


def platform_safe_zone(fmt: str) -> Dict[str, float]:
    """Bands covered by the app's own UI on stories / WhatsApp status."""
    if fmt in ("story", "whatsapp_status"):
        return {"top": 0.09, "bottom": 0.12}
    return {"top": 0.0, "bottom": 0.0}


def address_text(o: Optional[Dict[str, Any]]) -> str:
    if not o:
        return ""
    line1 = ", ".join(x for x in [o.get("name"), o.get("city")
                                  if o.get("city") and o["city"].lower() not in o.get("name", "").lower()
                                  else ""] if x)
    contact = "   ".join(x for x in [
        o.get("phone") and f"Call {o['phone']}",
        o.get("whatsapp") and o["whatsapp"] != o.get("phone") and f"WhatsApp {o['whatsapp']}",
        o.get("website")] if x)
    return "\n".join(x for x in [line1, o.get("address"), contact] if x)


def build_layout(brief: Dict[str, Any], spec: Dict[str, Any], outlet: Optional[Dict[str, Any]],
                 dealer_logo: Optional[str], oem_logo: Optional[str],
                 vehicle: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    fmt = brief.get("format") or "ig_square"
    cv = canvas_for(fmt)
    w, h = cv["w"], cv["h"]
    landscape = w / h > 1.3
    safe = platform_safe_zone(fmt)
    mx = max(0.04, spec["safe_margin_pct"] / 100)
    # Equal physical margin on both axes — but capped, or a 3:1 web banner
    # loses 30% of its height to margins and the buttons shrink to slivers.
    my = min(mx * (w / h), 0.07)
    top = safe["top"] + my
    min_dim = min(w, h)
    c = spec["colors"]
    preset = brief.get("layout_preset") or "classic"
    layers: List[Dict[str, Any]] = []

    logo_w = max(spec["logo"]["min_width_pct"] / 100, 0.17 if landscape else 0.24)
    logo_h = (min_dim * (0.13 if landscape else 0.10)) / h
    panel_on = spec["address_panel"] and bool(outlet)
    panel_h = (min_dim * (0.15 if landscape else 0.13)) / h if panel_on else 0
    panel_y = 1 - safe["bottom"] - panel_h
    disc_h = (min_dim * 0.05) / h if brief.get("disclaimer") else 0
    content_bottom = panel_y - disc_h - my * 0.6

    layers.append({"id": "scrim", "type": "scrim", "role": "scrim",
                   "box": {"x": 0, "y": 0, "w": 1, "h": 1 if landscape else 0.45}})

    mode = spec["logo_mode"]
    dealer_left = spec["logo"]["dealer_position"] != "top-right"
    if mode in ("both", "dealer_only"):
        layers.append({"id": "dealer_logo", "type": "logo", "role": "dealer_logo", "asset_id": dealer_logo,
                       "box": {"x": mx if dealer_left else 1 - mx - logo_w, "y": top, "w": logo_w, "h": logo_h},
                       "align": "left" if dealer_left else "right"})
    if mode in ("both", "oem_only"):
        oem_left = (not dealer_left) if mode == "both" else False
        layers.append({"id": "oem_logo", "type": "logo", "role": "oem_logo", "asset_id": oem_logo,
                       "box": {"x": mx if oem_left else 1 - mx - logo_w, "y": top, "w": logo_w, "h": logo_h},
                       "align": "left" if oem_left else "right"})

    has_logo = mode != "none"
    text_top = top + (logo_h + my * 0.8 if has_logo else my * 0.2)
    has_offer = bool(brief.get("offer"))
    T = c["text"]

    def text(role, txt, box, weight, align, max_px):
        layers.append({"id": role, "type": "text", "role": role, "text": txt, "box": box,
                       "color": T, "weight": weight, "align": align, "max_px": max_px})

    def badge(role, txt, box, bg, fg, weight):
        layers.append({"id": role, "type": "badge", "role": role, "text": txt, "box": box,
                       "bg": bg, "color": fg, "weight": weight, "align": "center"})

    if landscape:
        col_w = 0.47 - mx
        avail = content_bottom - text_top
        gap = avail * 0.04
        row_h = min(0.15, max(avail * 0.2, 0.10))
        has_row = has_offer or bool(brief.get("cta"))
        sub_on = bool(brief.get("subheadline")) and preset != "minimal"
        head_h = (avail - (row_h + gap if has_row else 0) - (avail * 0.17 + gap if sub_on else 0)) \
            * (1 if preset == "bold" else 0.92)
        y = text_top
        text("headline", brief.get("headline", ""), {"x": mx, "y": y, "w": col_w, "h": head_h},
             800, "left", 96 if preset == "bold" else 80)
        y += head_h + gap
        if sub_on:
            text("subheadline", brief["subheadline"], {"x": mx, "y": y, "w": col_w, "h": avail * 0.17},
                 500, "left", 32)
        if has_row:
            row_y = content_bottom - row_h
            offer_w = col_w * 0.58 if brief.get("cta") else col_w
            if has_offer:
                badge("offer", brief["offer"], {"x": mx, "y": row_y, "w": offer_w, "h": row_h},
                      c["accent"], "#111111", 800)
            if brief.get("cta"):
                badge("cta", brief["cta"], {"x": mx + offer_w + col_w * 0.03 if has_offer else mx,
                                             "y": row_y + row_h * 0.1,
                                             "w": col_w * 0.39 if has_offer else col_w * 0.5,
                                             "h": row_h * 0.8}, "#FFFFFF", c["primary"], 700)
        if vehicle:
            layers.append({"id": "vehicle", "type": "image", "role": "vehicle", "asset_id": vehicle["id"],
                           "mode": "cutout" if vehicle.get("has_alpha") else "framed",
                           "box": {"x": 0.5, "y": text_top, "w": 0.47, "h": content_bottom - text_top}})
    else:
        y = text_top
        tw = 1 - 2 * mx
        if preset == "offer_top" and has_offer:
            badge("offer", brief["offer"], {"x": mx + tw * 0.125, "y": y, "w": tw * 0.75,
                                            "h": (min_dim * 0.085) / h}, c["accent"], "#111111", 800)
            y += (min_dim * 0.1) / h
        head_h = (min_dim * (0.22 if preset == "bold" else 0.14 if preset == "minimal" else 0.16)) / h
        text("headline", brief.get("headline", ""), {"x": mx, "y": y, "w": tw, "h": head_h},
             800, "center", 110 if preset == "bold" else 84)
        y += head_h + (min_dim * 0.01) / h
        if brief.get("subheadline") and preset != "minimal":
            sh = (min_dim * 0.075) / h
            text("subheadline", brief["subheadline"], {"x": mx + tw * 0.08, "y": y, "w": tw * 0.84, "h": sh},
                 500, "center", 38)
            y += sh + (min_dim * 0.015) / h
        # The scrim must reach past the copy it protects, not stop at a fixed 45%.
        layers[0]["box"]["h"] = min(0.8, max(0.45, y + 0.08))
        cta_h = (min_dim * 0.07) / h if brief.get("cta") else 0
        offer_h = (min_dim * 0.085) / h if has_offer and preset != "offer_top" else 0
        vehicle_bottom = content_bottom - max(cta_h, offer_h) - (min_dim * 0.02) / h
        if vehicle:
            layers.append({"id": "vehicle", "type": "image", "role": "vehicle", "asset_id": vehicle["id"],
                           "mode": "cutout" if vehicle.get("has_alpha") else "framed",
                           "box": {"x": mx * 0.5, "y": y, "w": 1 - mx, "h": max(0.12, vehicle_bottom - y)}})
        row_y = content_bottom - max(cta_h, offer_h)
        if offer_h:
            badge("offer", brief["offer"], {"x": mx, "y": row_y, "w": tw * 0.6 if brief.get("cta") else tw,
                                            "h": offer_h}, c["accent"], "#111111", 800)
        if cta_h:
            badge("cta", brief["cta"], {"x": mx + tw * 0.63 if offer_h else mx + tw * 0.3,
                                        "y": row_y + ((offer_h - cta_h) / 2 if offer_h else 0),
                                        "w": tw * 0.37 if offer_h else tw * 0.4, "h": cta_h},
                  "#FFFFFF", c["primary"], 700)

    if brief.get("disclaimer"):
        layers.append({"id": "disclaimer", "type": "text", "role": "disclaimer", "text": brief["disclaimer"],
                       "box": {"x": mx, "y": panel_y - disc_h - my * 0.2, "w": 1 - 2 * mx, "h": disc_h},
                       "color": "#FFFFFF", "weight": 500, "align": "center", "max_px": 20})
    if panel_on:
        layers.append({"id": "address", "type": "panel", "role": "address", "text": address_text(outlet),
                       "box": {"x": 0, "y": panel_y, "w": 1, "h": panel_h}, "bg": c["panel"],
                       "color": c["panel_text"], "weight": 500, "align": "center", "max_px": 28})
    return {"canvas": {"w": w, "h": h, "format": fmt},
            "background": {"color": c["primary"]}, "preset": preset, "layers": layers}
