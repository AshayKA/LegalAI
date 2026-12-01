"""
Compositor: renders a layer document to pixels with Pillow.

Uploaded logo and vehicle files are placed as-is — resized only, aspect ratio
preserved — never regenerated. Alongside the image it returns measurements
(where each element really landed, the font size it needed, whether text had to
be squeezed, and its contrast against what is actually behind it), which the
Brand Check then verifies. Ported from the partner's sharp-based render.ts.
"""
from __future__ import annotations

import io
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFilter, ImageFont, features

FONT_DIR = Path(__file__).parent / "fonts"
_RAQM = features.check("raqm")          # proper Indic shaping; present in production

_SCRIPTS = [  # (first, last codepoint, font family)
    (0x0C80, 0x0CFF, "NotoSansKannada"), (0x0900, 0x097F, "NotoSansDevanagari"),
    (0x0D00, 0x0D7F, "NotoSansMalayalam"), (0x0B80, 0x0BFF, "NotoSansTamil"),
    (0x0C00, 0x0C7F, "NotoSansTelugu"),
]
_font_cache: Dict[Tuple[str, int], ImageFont.FreeTypeFont] = {}

AssetLoader = Callable[[str], Optional[bytes]]


def _family_for(text: str) -> str:
    counts: Dict[str, int] = {}
    for ch in text:
        o = ord(ch)
        for a, b, fam in _SCRIPTS:
            if a <= o <= b:
                counts[fam] = counts.get(fam, 0) + 1
    return max(counts, key=counts.get) if counts else "PlusJakartaSans"


def _font(text: str, weight: int, size: int) -> ImageFont.FreeTypeFont:
    fam = _family_for(text)
    if fam == "PlusJakartaSans":
        style = "ExtraBold" if weight >= 800 else "Bold" if weight >= 650 else "Medium"
    else:
        style = "Bold" if weight >= 650 else "Medium"
    key = (f"{fam}-{style}", size)
    if key not in _font_cache:
        kw = {"layout_engine": ImageFont.Layout.RAQM} if _RAQM else {}
        _font_cache[key] = ImageFont.truetype(str(FONT_DIR / f"{fam}-{style}.ttf"), size, **kw)
    return _font_cache[key]


def _hex(c: str) -> Tuple[int, int, int]:
    c = (c or "#000000").lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def luminance(rgb) -> float:
    def f(v):
        s = v / 255
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4
    r, g, b = rgb[:3]
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def contrast(a, b) -> float:
    l1, l2 = sorted([luminance(a), luminance(b)], reverse=True)
    return (l1 + 0.05) / (l2 + 0.05)


def _avg(img: Image.Image, r: Dict[str, int]) -> Tuple[float, float, float]:
    box = (max(0, r["x"]), max(0, r["y"]), min(img.width, r["x"] + r["w"]), min(img.height, r["y"] + r["h"]))
    if box[2] <= box[0] or box[3] <= box[1]:
        return (0, 0, 0)
    small = img.crop(box).convert("RGB").resize((8, 8))
    px = list(small.getdata())
    return tuple(sum(p[i] for p in px) / len(px) for i in range(3))  # type: ignore[return-value]


# ------------------------------------------------------------------ text fit

def _wrap(text: str, font, width: int) -> List[str]:
    lines: List[str] = []
    for para in text.split("\n"):
        cur = ""
        for word in para.split():
            trial = f"{cur} {word}".strip()
            if not cur or font.getlength(trial) <= width:
                cur = trial
            else:
                lines.append(cur)
                cur = word
        lines.append(cur)
    return [l for l in lines if l] or [""]


def fit_text(text: str, weight: int, box_w: int, box_h: int, max_px: int):
    """Largest size at which the wrapped text fits the box. Returns
    (font, lines, line_height, size, overflow)."""
    size = max(9, min(max_px, int(box_h * 0.9)))
    while True:
        f = _font(text, weight, size)
        lines = _wrap(text, f, box_w)
        lh = int(size * 1.18)
        widest = max(f.getlength(l) for l in lines)
        if (lh * len(lines) <= box_h and widest <= box_w) or size <= 9:
            return f, lines, lh, size, not (lh * len(lines) <= box_h and widest <= box_w)
        size = max(9, int(size * 0.92))


def _draw_text(canvas: Image.Image, layer: Dict[str, Any], r: Dict[str, int], pad_x: int, pad_y: int):
    text = (layer.get("text") or "").strip()
    if not text:
        return None
    bw, bh = r["w"] - 2 * pad_x, r["h"] - 2 * pad_y
    f, lines, lh, size, overflow = fit_text(text, layer.get("weight", 500), bw, bh, layer.get("max_px", 96))
    block_h = lh * len(lines)
    y0 = r["y"] + pad_y + max(0, (bh - block_h) // 2)
    d = ImageDraw.Draw(canvas)
    color = _hex(layer.get("color", "#FFFFFF"))
    align = layer.get("align", "left")
    xs, widest = [], 0
    for i, line in enumerate(lines):
        lw = int(f.getlength(line))
        widest = max(widest, lw)
        x = r["x"] + pad_x + (0 if align == "left" else (bw - lw) // 2 if align == "center" else bw - lw)
        xs.append(x)
        # A soft shadow keeps white type readable on busy scenes (not on badges/panels).
        if layer["type"] == "text":
            d.text((x + max(1, size // 28), y0 + i * lh + max(1, size // 28)), line, font=f, fill=(0, 0, 0, 110))
        d.text((x, y0 + i * lh), line, font=f, fill=color + (255,))
    return {"x": min(xs), "y": y0, "w": widest, "h": block_h, "size": size, "overflow": overflow}


def _rounded(size: Tuple[int, int], radius: int, fill, opacity: float = 1.0) -> Image.Image:
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(img).rounded_rectangle([0, 0, size[0] - 1, size[1] - 1], radius=radius,
                                          fill=_hex(fill) + (int(255 * opacity),))
    return img


# ---------------------------------------------------------------- background

def _background(doc: Dict[str, Any], scene: Optional[bytes]) -> Image.Image:
    w, h = doc["canvas"]["w"], doc["canvas"]["h"]
    if scene:
        src = Image.open(io.BytesIO(scene)).convert("RGB")
        sw, sh = src.size
        if abs((sw / sh) / (w / h) - 1) > 0.6:
            # Very different shape (e.g. a square scene for a wide banner): fill
            # with a blurred copy and place the scene whole, instead of a brutal crop.
            back = src.resize((w, h)).filter(ImageFilter.GaussianBlur(40))
            s = min(w / sw, h / sh)
            front = src.resize((int(sw * s), int(sh * s)))
            back.paste(front, ((w - front.width) // 2, (h - front.height) // 2))
            return back.convert("RGBA")
        s = max(w / sw, h / sh)
        img = src.resize((max(w, int(sw * s)), max(h, int(sh * s))), Image.LANCZOS)
        l, t = (img.width - w) // 2, (img.height - h) // 2
        return img.crop((l, t, l + w, t + h)).convert("RGBA")
    # No scene: a designed brand gradient, never a flat block.
    base = _hex(doc["background"]["color"])
    dark = tuple(int(v * 0.35) for v in base)
    img = Image.new("RGB", (w, h))
    px = img.load()
    cx, cy = w * 0.7, h * 0.35
    md = (w * w + h * h) ** 0.5
    for yy in range(0, h, 2):
        for xx in range(0, w, 2):
            t = min(1.0, ((xx - cx) ** 2 + (yy - cy) ** 2) ** 0.5 / (md * 0.75))
            col = tuple(int(base[i] * (1 - t) + dark[i] * t) for i in range(3))
            px[xx, yy] = col
            if xx + 1 < w: px[xx + 1, yy] = col
            if yy + 1 < h:
                px[xx, yy + 1] = col
                if xx + 1 < w: px[xx + 1, yy + 1] = col
    return img.convert("RGBA")


# --------------------------------------------------------------------- render

def render(doc: Dict[str, Any], scene: Optional[bytes], load_asset: AssetLoader) -> Tuple[bytes, List[Dict[str, Any]]]:
    w, h = doc["canvas"]["w"], doc["canvas"]["h"]
    canvas = _background(doc, scene)
    measured: List[Dict[str, Any]] = []

    def px(l):
        b = l["box"]
        return {"x": round(b["x"] * w), "y": round(b["y"] * h),
                "w": max(1, round(b["w"] * w)), "h": max(1, round(b["h"] * h))}

    for l in doc["layers"]:
        if l.get("hidden"):
            continue
        r = px(l)
        t = l["type"]
        if t == "scrim":
            # Follow the CANVAS shape, not the scrim box: text sits on the left of
            # a landscape post and across the top of a square/portrait one. Using
            # the box shape (as the original did) faded square posts sideways and
            # left a hard line where the scrim stopped.
            horiz = w / h > 1.3
            grad = Image.new("L", (256, 1) if horiz else (1, 256))
            # Hold the darkness over the copy, then ease out — a straight linear
            # fade was nearly transparent by the time it reached the subheadline.
            grad.putdata([int(175 * (1 - (i / 255) ** 1.8)) for i in range(256)])
            mask = grad.resize((r["w"], r["h"]))
            shade = Image.new("RGBA", (r["w"], r["h"]), (0, 0, 0, 255))
            shade.putalpha(mask)
            canvas.alpha_composite(shade, (r["x"], r["y"]))
            continue

        if t in ("logo", "image"):
            data = load_asset(l["asset_id"]) if l.get("asset_id") else None
            if not data:
                measured.append({"id": l["id"], "role": l["role"], "rect": r, "missing_asset": True})
                continue
            src = Image.open(io.BytesIO(data)).convert("RGBA")
            if t == "image" and l.get("mode") == "framed":
                pad = max(4, round(min(r["w"], r["h"]) * 0.02))
                iw, ih = r["w"] - 2 * pad, r["h"] - 2 * pad
                s = max(iw / src.width, ih / src.height)
                ph = src.resize((max(iw, int(src.width * s)), max(ih, int(src.height * s))), Image.LANCZOS)
                l0, t0 = (ph.width - iw) // 2, (ph.height - ih) // 2
                ph = ph.crop((l0, t0, l0 + iw, t0 + ih))
                m = Image.new("L", (iw, ih), 0)
                ImageDraw.Draw(m).rounded_rectangle([0, 0, iw - 1, ih - 1], radius=round(min(iw, ih) * 0.04), fill=255)
                ph.putalpha(m)
                canvas.alpha_composite(_rounded((r["w"], r["h"]), round(min(r["w"], r["h"]) * 0.05), "#FFFFFF", 0.9),
                                       (r["x"], r["y"]))
                canvas.alpha_composite(ph, (r["x"] + pad, r["y"] + pad))
                measured.append({"id": l["id"], "role": l["role"], "rect": r})
                continue
            s = min(r["w"] / src.width, r["h"] / src.height)
            fit = src.resize((max(1, int(src.width * s)), max(1, int(src.height * s))), Image.LANCZOS)
            if t == "logo":
                top = r["y"]
                left = r["x"] + r["w"] - fit.width if l.get("align") == "right" else r["x"]
                # A dark logo on a dark scene vanishes. Measure it against what is
                # behind it; if it would, seat it on a white plate instead.
                alpha = fit.getchannel("A")
                if alpha.getextrema()[0] < 250:        # transparent background
                    solid = [px for px, a in zip(fit.convert("RGB").getdata(), alpha.getdata()) if a > 128]
                    if solid:
                        logo_rgb = tuple(sum(c[i] for c in solid) / len(solid) for i in range(3))
                        under = _avg(canvas, {"x": left, "y": top, "w": fit.width, "h": fit.height})
                        if contrast(logo_rgb, under) < 2.2:
                            p = max(6, fit.height // 6)
                            # keep the plate inside the canvas by nudging the logo
                            left = min(max(left, p), w - fit.width - p)
                            top = max(top, p)
                            canvas.alpha_composite(
                                _rounded((fit.width + 2 * p, fit.height + 2 * p), p, "#FFFFFF", 0.95),
                                (left - p, top - p))
                canvas.alpha_composite(fit, (left, top))
            else:
                left = r["x"] + (r["w"] - fit.width) // 2
                top = r["y"] + r["h"] - fit.height                 # vehicles sit on the floor line
                sh_h = max(4, int(fit.height * 0.16))
                shadow = Image.new("RGBA", (fit.width, sh_h), (0, 0, 0, 0))
                ImageDraw.Draw(shadow).ellipse([fit.width * 0.04, 0, fit.width * 0.96, sh_h], fill=(0, 0, 0, 120))
                shadow = shadow.filter(ImageFilter.GaussianBlur(max(2, sh_h // 4)))
                canvas.alpha_composite(shadow, (left, min(h - sh_h, top + fit.height - int(sh_h * 0.6))))
                canvas.alpha_composite(fit, (left, top))
            measured.append({"id": l["id"], "role": l["role"],
                             "rect": {"x": left, "y": top, "w": fit.width, "h": fit.height}})
            continue

        # text / badge / panel
        pad_x = 0 if t == "text" else round(r["h"] * (0.3 if t == "badge" else 0.25))
        pad_y = 0 if t == "text" else round(r["h"] * 0.14)
        if t in ("badge", "panel"):
            canvas.alpha_composite(_rounded((r["w"], r["h"]), 0 if t == "panel" else r["h"] // 2,
                                            l.get("bg", "#FFFFFF"), 0.94 if t == "panel" else 1.0),
                                   (r["x"], r["y"]))
        under = _hex(l["bg"]) if l.get("bg") else _avg(canvas, r)
        got = _draw_text(canvas, l, r, pad_x, pad_y)
        if not got:
            measured.append({"id": l["id"], "role": l["role"], "rect": r, "font_px": 0})
            continue
        measured.append({"id": l["id"], "role": l["role"],
                         "rect": {k: got[k] for k in ("x", "y", "w", "h")},
                         "font_px": got["size"], "overflow": got["overflow"],
                         "contrast": round(contrast(_hex(l.get("color", "#FFFFFF")), under), 2)})

    out = io.BytesIO()
    canvas.convert("RGB").save(out, format="PNG", optimize=True)
    return out.getvalue(), measured


def export(png: bytes, fmt: str) -> bytes:
    if fmt in ("jpg", "jpeg"):
        b = io.BytesIO()
        Image.open(io.BytesIO(png)).convert("RGB").save(b, format="JPEG", quality=92, optimize=True)
        return b.getvalue()
    return png


def thumbnail(png: bytes, size: int = 480) -> bytes:
    im = Image.open(io.BytesIO(png)).convert("RGB")
    im.thumbnail((size, size))
    b = io.BytesIO()
    im.save(b, format="JPEG", quality=82)
    return b.getvalue()
