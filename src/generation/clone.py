"""
Document Clone — rebuild a scanned document as an editable file.

Pipeline
  1. rasterise the source (PDF page or photo) at high resolution
  2. ask the vision model for a STRUCTURED layout: headings, paragraphs, lists,
     tables and the bounding boxes of any images/logos/stamps/signatures
  3. crop those regions from the ORIGINAL pixels — images are never OCR'd, so
     logos, seals and signatures survive untouched
  4. rebuild the document as editable HTML / Word / PDF, in reading order

Translation mode re-writes only the text blocks; images, tables and structure
are left exactly as they are.
"""
from __future__ import annotations

import base64
import io
import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

MAX_PAGES = 10
RENDER_DPI = 200

VISUAL_PROMPT = """Analyse this page and return every TEXT region with its position.

Return ONLY this JSON:
{"regions":[{"text":"the exact text in this region","box":[ymin,xmin,ymax,xmax],
             "align":"left|center|right","bold":true,"size":"title|heading|body|small"}]}

RULES:
- One region per visually distinct run of text (a heading, a line, a list item,
  a table cell, a caption). Keep them small and tight rather than merging blocks.
- box = integers 0-1000 normalised to the page (ymin, xmin, ymax, xmax). The box
  must tightly enclose ONLY that text.
- Transcribe exactly, in the original language and script.
- Do NOT include logos, photos, stamps, signatures or decorative graphics —
  only regions that are actual readable text.
- No commentary, no code fences — only the JSON object."""

LAYOUT_PROMPT = """Analyse this document page and return its STRUCTURE as JSON.

Return ONLY this JSON object:
{"blocks":[
  {"type":"heading","level":1,"text":"..."},
  {"type":"paragraph","text":"..."},
  {"type":"list","ordered":false,"items":["...","..."]},
  {"type":"table","header":["col1","col2"],"rows":[["a","b"]]},
  {"type":"image","box":[ymin,xmin,ymax,xmax],"label":"logo|photo|stamp|signature|chart|diagram"}
]}

RULES:
- List blocks in READING ORDER (top to bottom, and left-to-right within columns).
- Transcribe text EXACTLY as printed, keeping the original language and script
  (English in Latin, Kannada in Kannada script, Hindi in Devanagari).
- For "image" blocks give the bounding box as integers 0-1000, normalised to the
  page (ymin, xmin, ymax, xmax). Do NOT transcribe what is inside an image —
  logos, stamps, signatures, photos and charts must stay as pictures.
- Use "table" whenever content is laid out in rows and columns; keep every cell.
- Do not invent content. If a region is illegible, use "[illegible]".
- No commentary, no markdown fences — only the JSON object."""

TRANSLATE_BLOCKS_PROMPT = """Translate the text in this document structure into {lang}.

Return the SAME JSON shape with the same blocks in the same order. Translate only
the human-readable text ("text", "items", "header", "rows" values). Keep:
- every "image" block unchanged (including its box),
- numbers, dates, monetary amounts, and proper names as they are,
- the block order and table shape identical.
Return ONLY the JSON object."""

LANG_NAMES = {
    "en": "English", "hi": "Hindi", "kn": "Kannada", "ta": "Tamil",
    "te": "Telugu", "ml": "Malayalam", "mr": "Marathi", "fr": "French",
    "de": "German", "ar": "Arabic", "ja": "Japanese",
}


# --------------------------------------------------------------- rasterising

def page_images(path: Path) -> List[bytes]:
    """Return PNG bytes for each page (PDFs rasterised; images passed through)."""
    ext = path.suffix.lower()
    if ext == ".pdf":
        import fitz
        out = []
        with fitz.open(str(path)) as doc:
            mat = fitz.Matrix(RENDER_DPI / 72, RENDER_DPI / 72)
            for i, page in enumerate(doc):
                if i >= MAX_PAGES:
                    break
                out.append(page.get_pixmap(matrix=mat, alpha=False).tobytes("png"))
        return out
    from PIL import Image
    img = Image.open(io.BytesIO(path.read_bytes()))
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return [buf.getvalue()]


# ------------------------------------------------------------ layout reading

def _vision_json(prompt: str, png: bytes) -> Dict[str, Any]:
    from ..core.llm import get_llm
    from ..config import get_settings
    url = "data:image/png;base64," + base64.b64encode(png).decode()
    content = [{"type": "text", "text": prompt},
               {"type": "image_url", "image_url": {"url": url}}]
    return get_llm().complete_json(
        [{"role": "user", "content": content}],
        max_tokens=get_settings().llm.max_tokens, temperature=0.0,
    )


def read_layout(png: bytes) -> List[Dict[str, Any]]:
    try:
        data = _vision_json(LAYOUT_PROMPT, png)
    except Exception:
        logger.exception("Layout analysis failed")
        return []
    blocks = data.get("blocks")
    return blocks if isinstance(blocks, list) else []


def translate_blocks(blocks: List[Dict[str, Any]], target: str) -> List[Dict[str, Any]]:
    """Translate text content while leaving images and structure intact."""
    from ..core.llm import get_llm
    from ..config import get_settings
    lang = LANG_NAMES.get(target, "English")
    payload = json.dumps({"blocks": blocks}, ensure_ascii=False)[:60000]
    try:
        out = get_llm().complete_json(
            [{"role": "system", "content": TRANSLATE_BLOCKS_PROMPT.format(lang=lang)},
             {"role": "user", "content": payload}],
            max_tokens=get_settings().llm.max_tokens, temperature=0.1,
        )
        new = out.get("blocks")
        if isinstance(new, list) and new:
            # keep original image boxes — the model must not move pictures
            imgs = [b for b in blocks if b.get("type") == "image"]
            k = 0
            for b in new:
                if b.get("type") == "image" and k < len(imgs):
                    b["box"] = imgs[k].get("box"); k += 1
            return new
    except Exception:
        logger.exception("Block translation failed")
    return blocks


# --------------------------------------------------------------- image crops

def crop_regions(png: bytes, blocks: List[Dict[str, Any]]) -> Dict[int, bytes]:
    """Crop each image block from the ORIGINAL page pixels (never OCR'd)."""
    from PIL import Image
    crops: Dict[int, bytes] = {}
    try:
        img = Image.open(io.BytesIO(png))
    except Exception:
        return crops
    W, H = img.size
    for i, b in enumerate(blocks):
        if b.get("type") != "image":
            continue
        box = b.get("box") or []
        if len(box) != 4:
            continue
        try:
            ymin, xmin, ymax, xmax = [float(v) for v in box]
            l, t = int(xmin / 1000 * W), int(ymin / 1000 * H)
            r, bt = int(xmax / 1000 * W), int(ymax / 1000 * H)
            # The model's boxes run tight and often clip logos ("TOYO…" instead of
            # "TOYOTA"), so pad generously before cropping.
            pad_x, pad_y = int((r - l) * 0.06) + 8, int((bt - t) * 0.06) + 8
            l, t = max(0, l - pad_x), max(0, t - pad_y)
            r, bt = min(W, r + pad_x), min(H, bt + pad_y)
            if r - l < 12 or bt - t < 12:      # ignore slivers
                continue
            buf = io.BytesIO()
            img.crop((l, t, r, bt)).save(buf, format="PNG")
            crops[i] = buf.getvalue()
        except Exception:
            continue
    return crops


# ----------------------------------------------------------------- rendering

def _esc(s: Any) -> str:
    return (str(s if s is not None else "")
            .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


import re as _re
_LEAD_NUM = _re.compile(r"^\s*(?:\(?\d{1,2}[.)]|[ivxIVX]{1,4}[.)]|[a-zA-Z][.)]|[-•*])\s+")


def _list_items(block: Dict[str, Any]) -> List[str]:
    """Strip the numbering the model leaves in the text — the list renders its own,
    otherwise clauses come out as '1. 1. …'."""
    out = []
    for x in (block.get("items") or []):
        s = str(x if x is not None else "")
        out.append(_LEAD_NUM.sub("", s, count=1).strip() or s.strip())
    return out


def to_html(pages: List[Tuple[List[Dict[str, Any]], Dict[int, bytes]]],
            title: str = "Document") -> str:
    """Rebuild as standalone HTML with images embedded."""
    parts = [
        "<!doctype html><html><head><meta charset='utf-8'>",
        f"<title>{_esc(title)}</title><style>",
        "body{font-family:Georgia,'Times New Roman',serif;max-width:820px;margin:32px auto;",
        "padding:0 28px;color:#111;line-height:1.6}",
        "h1{font-size:1.7rem}h2{font-size:1.35rem}h3{font-size:1.13rem}",
        "table{border-collapse:collapse;width:100%;margin:14px 0}",
        "td,th{border:1px solid #999;padding:7px 9px;text-align:left;vertical-align:top}",
        "th{background:#f2f2f2}img{max-width:100%;height:auto;margin:12px 0}",
        ".page+.page{border-top:1px dashed #bbb;margin-top:34px;padding-top:26px}",
        "</style></head><body>",
    ]
    for blocks, crops in pages:
        parts.append("<div class='page'>")
        for i, b in enumerate(blocks):
            t = b.get("type")
            if t == "heading":
                lvl = min(4, max(1, int(b.get("level") or 2)))
                parts.append(f"<h{lvl}>{_esc(b.get('text'))}</h{lvl}>")
            elif t == "paragraph":
                parts.append(f"<p>{_esc(b.get('text'))}</p>")
            elif t == "list":
                tag = "ol" if b.get("ordered") else "ul"
                items = "".join(f"<li>{_esc(x)}</li>" for x in _list_items(b))
                parts.append(f"<{tag}>{items}</{tag}>")
            elif t == "table":
                head = b.get("header") or []
                rows = b.get("rows") or []
                h = ("<tr>" + "".join(f"<th>{_esc(c)}</th>" for c in head) + "</tr>") if head else ""
                r = "".join("<tr>" + "".join(f"<td>{_esc(c)}</td>" for c in row) + "</tr>"
                            for row in rows)
                parts.append(f"<table>{h}{r}</table>")
            elif t == "image" and i in crops:
                b64 = base64.b64encode(crops[i]).decode()
                parts.append(f"<img src='data:image/png;base64,{b64}' alt='{_esc(b.get('label') or 'image')}'/>")
        parts.append("</div>")
    parts.append("</body></html>")
    return "".join(parts)


def to_docx(pages: List[Tuple[List[Dict[str, Any]], Dict[int, bytes]]],
            title: str = "Document") -> bytes:
    """Rebuild as an editable Word document."""
    from docx import Document
    from docx.shared import Inches
    doc = Document()
    for pi, (blocks, crops) in enumerate(pages):
        if pi:
            doc.add_page_break()
        for i, b in enumerate(blocks):
            t = b.get("type")
            try:
                if t == "heading":
                    doc.add_heading(str(b.get("text") or ""), min(4, max(1, int(b.get("level") or 2))))
                elif t == "paragraph":
                    doc.add_paragraph(str(b.get("text") or ""))
                elif t == "list":
                    style = "List Number" if b.get("ordered") else "List Bullet"
                    for x in _list_items(b):
                        doc.add_paragraph(x, style=style)
                elif t == "table":
                    head = b.get("header") or []
                    rows = b.get("rows") or []
                    ncols = len(head) or (len(rows[0]) if rows else 0)
                    if not ncols:
                        continue
                    table = doc.add_table(rows=0, cols=ncols)
                    table.style = "Table Grid"
                    if head:
                        cells = table.add_row().cells
                        for c, v in zip(cells, head):
                            c.text = str(v)
                    for row in rows:
                        cells = table.add_row().cells
                        for c, v in zip(cells, row):
                            c.text = str(v)
                elif t == "image" and i in crops:
                    doc.add_picture(io.BytesIO(crops[i]), width=Inches(5.4))
            except Exception:
                logger.debug("Skipped a block while building DOCX", exc_info=True)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def to_pdf(html: str) -> bytes:
    """Render the rebuilt HTML to PDF (same engine used for the handbook)."""
    import tempfile
    from playwright.sync_api import sync_playwright
    with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8") as fh:
        fh.write(html)
        p = fh.name
    try:
        with sync_playwright() as pw:
            b = pw.chromium.launch()
            page = b.new_page()
            page.goto("file://" + p, wait_until="load")
            pdf = page.pdf(format="A4", print_background=True,
                           margin={"top": "16mm", "bottom": "16mm",
                                   "left": "14mm", "right": "14mm"})
            b.close()
            return pdf
    finally:
        Path(p).unlink(missing_ok=True)


# ------------------------------------------------- visual (design-preserving)

_FONT_DIR = Path(__file__).resolve().parents[1] / "report" / "fonts"


def _font_for(text: str, size: int):
    """Pick a font that can actually draw this script."""
    from PIL import ImageFont
    kn = any(0x0C80 <= ord(c) <= 0x0CFF for c in text)
    dev = any(0x0900 <= ord(c) <= 0x097F for c in text)
    candidates = []
    if kn:
        candidates.append(_FONT_DIR / "NotoSansKannada-Regular.ttf")
    if dev:
        candidates.append(_FONT_DIR / "NotoSansDevanagari-Regular.ttf")
    candidates += [_FONT_DIR / "NotoSansKannada-Regular.ttf",
                   Path("/System/Library/Fonts/Supplemental/Arial Unicode.ttf"),
                   Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")]
    for c in candidates:
        try:
            if c.exists():
                return ImageFont.truetype(str(c), size)
        except Exception:
            continue
    return ImageFont.load_default()


def read_text_regions(png: bytes) -> List[Dict[str, Any]]:
    try:
        data = _vision_json(VISUAL_PROMPT, png)
    except Exception:
        logger.exception("Visual region analysis failed")
        return []
    regions = data.get("regions")
    return regions if isinstance(regions, list) else []


def translate_regions(regions: List[Dict[str, Any]], target: str) -> List[Dict[str, Any]]:
    """Translate each region to FIT its box.

    Indic translations usually run longer than the English they replace, which
    would overflow a fixed design. So rather than shrinking type until it is
    unreadable, we tell the model the space available and ask it to convey the
    same meaning concisely — the way a human designer localises a layout.
    """
    from ..core.llm import get_llm
    from ..config import get_settings
    texts = [r.get("text", "") for r in regions]
    lang = LANG_NAMES.get(target, "English")

    # Budget per region: how many characters comfortably fit in its box, based on
    # the original text's density (chars per unit of box width).
    budgets = []
    for r in regions:
        box = r.get("box") or [0, 0, 0, 0]
        try:
            w = max(1.0, float(box[3]) - float(box[1]))
            h = max(1.0, float(box[2]) - float(box[0]))
        except (TypeError, ValueError, IndexError):
            w = h = 100.0
        original = len(r.get("text") or "")
        # allow a little growth on roomy lines, none on tight ones
        budgets.append(max(6, int(original * (1.25 if w / max(h, 1) > 12 else 1.05))))

    items = [{"text": t, "max_chars": b} for t, b in zip(texts, budgets)]
    prompt = (
        f"Translate each item's text into {lang} for a FIXED-SIZE layout.\n"
        f'Return ONLY JSON {{"items":["...", "..."]}} with EXACTLY {len(texts)} strings '
        f"in the same order.\n"
        f"RULES:\n"
        f"- Each translation MUST fit within its \"max_chars\" limit. If a literal "
        f"translation is too long, shorten it: drop filler words, use a shorter "
        f"synonym, or convey the same meaning more concisely. Meaning matters more "
        f"than word-for-word fidelity.\n"
        f"- NEVER shorten or alter numbers, dates, amounts, or proper names — keep "
        f"those exactly as given even if that uses most of the budget.\n"
        f"- NEVER translate brand, company, product or person names. Return them "
        f"UNCHANGED in their original script — 'Catalyst Digi Solutions' stays "
        f"'Catalyst Digi Solutions', never a literal translation. The same applies to "
        f"taglines that form part of a logo lock-up, phone numbers, emails and URLs.\n"
        f"- Use natural native vocabulary, not transliterated English.\n"
        f"- Keep headings punchy; keep the tone of the original."
    )
    try:
        out = get_llm().complete_json(
            [{"role": "system", "content": prompt},
             {"role": "user", "content": json.dumps({"items": items}, ensure_ascii=False)[:60000]}],
            max_tokens=get_settings().llm.max_tokens, temperature=0.1,
        )
        items = out.get("items")
        if isinstance(items, list) and len(items) == len(regions):
            for r, t in zip(regions, items):
                if isinstance(t, str) and t.strip():
                    r["text"] = t
    except Exception:
        logger.exception("Region translation failed")
    return regions


def _bg_colour(img, box) -> tuple:
    """Sample the background just outside a text box so the patch blends in."""
    from PIL import Image
    l, t, r, b = box
    pad = 4
    strip = img.crop((max(0, l - pad), max(0, t - pad), min(img.width, r + pad), max(0, t)))
    if strip.width < 2 or strip.height < 1:
        strip = img.crop((max(0, l - pad), t, min(img.width, r + pad), min(img.height, t + 3)))
    try:
        small = strip.resize((1, 1), Image.LANCZOS)
        return small.getpixel((0, 0))[:3]
    except Exception:
        return (255, 255, 255)


def render_visual(png: bytes, regions: List[Dict[str, Any]]) -> bytes:
    """Keep the original page image, replacing only the text in place."""
    from PIL import Image, ImageDraw
    img = Image.open(io.BytesIO(png))
    if img.mode != "RGB":
        img = img.convert("RGB")
    W, H = img.size
    draw = ImageDraw.Draw(img)

    # Resolve every box first, so we can erase them ALL before drawing anything —
    # otherwise a later region's blur smears over text already drawn.
    placed = []
    for reg in regions:
        box = reg.get("box") or []
        text = (reg.get("text") or "").strip()
        if len(box) != 4 or not text:
            continue
        try:
            ymin, xmin, ymax, xmax = [float(v) for v in box]
        except (TypeError, ValueError):
            continue
        l, t = max(0, int(xmin / 1000 * W)), max(0, int(ymin / 1000 * H))
        r, b = min(W, int(xmax / 1000 * W)), min(H, int(ymax / 1000 * H))
        if r - l < 8 or b - t < 8:
            continue
        placed.append((reg, text, l, t, r, b))

    for _reg, _text, l, t, r, b in placed:
        # Erase the original text. A flat rectangle leaves obvious grey patches on
        # gradients and photos, so blur the region into itself instead — the text
        # dissolves while the underlying colours keep flowing.
        px, py = max(2, int((r - l) * 0.02)), max(3, int((b - t) * 0.25))
        ex, ey = max(0, l - px), max(0, t - py)
        ex2, ey2 = min(W, r + px), min(H, b + py)
        try:
            from PIL import ImageFilter
            patch = img.crop((ex, ey, ex2, ey2))
            radius = max(6, min(patch.width, patch.height))
            img.paste(patch.filter(ImageFilter.GaussianBlur(radius)), (ex, ey))
        except Exception:
            draw.rectangle([ex, ey, ex2, ey2], fill=_bg_colour(img, (l, t, r, b)))

    # Second pass: draw the new text onto the fully cleared page, so no region's
    # blur can smear over text that has already been drawn.
    for reg, text, l, t, r, b in placed:
        # The translation is already length-budgeted, so only a light size nudge
        # should ever be needed. Never shrink below ~80% or it looks wrong next to
        # the untouched parts of the design.
        box_h, box_w = b - t, r - l
        start = max(9, int(box_h * 0.78))
        floor = max(8, int(start * 0.8))
        size = start
        font = _font_for(text, size)
        while size > floor:
            font = _font_for(text, size)
            if draw.textlength(text, font=font) <= box_w:
                break
            size -= 1
        tw = draw.textlength(text, font=font)
        align = (reg.get("align") or "left").lower()
        x = l if align == "left" else (r - tw if align == "right" else l + (box_w - tw) / 2)
        y = t + max(0, (box_h - size) / 2)
        draw.text((max(l, x), y), text, font=font, fill=(17, 17, 17))

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


IMAGE_MODELS = ["gemini-3.1-flash-image", "gemini-2.5-flash-image"]

REDRAW_PROMPT = """Localise this page into {lang}. This is a REPRODUCTION task, not a \
redesign: the output must look like the same document produced by the same designer, \
with the language swapped.

REPRODUCE PIXEL-FOR-PIXEL — do not alter, restyle, move, crop or regenerate:
• the background (gradients, textures, photographs, imagery) and the page's aspect ratio
• every logo, icon, illustration, flag, emblem, badge, seal, stamp and signature
• all decorative elements: rules, dividers, frames, shapes, colour blocks, shadows
• the grid: margins, columns, alignment, spacing and the position of every block
• tables — same rows, columns, borders and cell alignment

TRANSLATE ONLY the readable body text into {lang}, and:
• match each original's font weight, size, colour, casing, alignment and emphasis, so \
headings stay headings and captions stay captions
• keep every translated string INSIDE its original text area — never overflow, never \
overlap a neighbouring element or run over artwork
• if the translation runs longer than the space, reword it shorter to fit rather than \
shrinking the type or letting it collide. Meaning matters more than literal wording
• render the script correctly: proper conjuncts, matras and ligatures, correctly spaced

NEVER TRANSLATE — reproduce these character-for-character, in their original script:
• brand, company, product and person names (a name is a name in every language)
• phone numbers, emails, website addresses and social handles
• numbers, dates, amounts, percentages, reference/registration numbers, addresses
• text that is part of a logo lock-up or a stamp/seal

DO NOT add anything of your own: no new text, captions, labels, watermarks, borders, \
signatures or decorative flourishes. Do not "improve" the design. Output the complete \
page, edge to edge, at the original proportions."""


def redraw_page(png: bytes, target: Optional[str]) -> Optional[bytes]:
    """Redraw a page with an image model, translating the text in place.

    This produces far better results than patching text boxes on design-heavy
    pages (posters, creatives): the model re-typesets the whole page, so fonts,
    colours and spacing stay coherent. Returns None if unavailable, so the caller
    can fall back to the region-replacement renderer.
    """
    import requests
    from ..config import get_settings
    key = get_settings().llm.google_api_key
    if not key:
        return None
    lang = LANG_NAMES.get(target or "", "")
    prompt = REDRAW_PROMPT.format(lang=lang or "the same language")
    body = {"contents": [{"parts": [
        {"text": prompt},
        {"inline_data": {"mime_type": "image/png",
                         "data": base64.b64encode(png).decode()}},
    ]}]}
    for model in IMAGE_MODELS:
        try:
            url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
                   f"{model}:generateContent?key={key}")
            j = requests.post(url, json=body, timeout=300).json()
            # Meter it — image calls used to bypass usage.py entirely, so Admin ›
            # Cost & usage under-reported Clone, the most expensive feature.
            um = j.get("usageMetadata") or {}
            if um:
                from ..core.usage import get_usage
                get_usage().record(model, um.get("promptTokenCount", 0),
                                   um.get("candidatesTokenCount", 0), kind="clone")
            for p in j["candidates"][0]["content"]["parts"]:
                d = p.get("inlineData") or p.get("inline_data")
                if d and d.get("data"):
                    logger.info("Page redrawn with %s", model)
                    return base64.b64decode(d["data"])
        except Exception:
            logger.warning("Image model %s failed", model, exc_info=True)
    return None


def clone_visual(path: Path, translate_to: Optional[str] = None):
    """Design-preserving clone: same page, translated text drawn in place."""
    out_pages, stats = [], {"pages": 0, "regions": 0, "engine": "image_model"}
    for png in page_images(path):
        # Preferred: let the image model re-typeset the whole page.
        redrawn = redraw_page(png, translate_to)
        if redrawn:
            out_pages.append(redrawn)
            stats["pages"] += 1
            continue

        # Fallback: patch individual text regions on the original image.
        stats["engine"] = "region_replace"
        regions = read_text_regions(png)
        if not regions:
            out_pages.append(png)
            stats["pages"] += 1
            continue
        if translate_to:
            regions = translate_regions(regions, translate_to)
        out_pages.append(render_visual(png, regions))
        stats["pages"] += 1
        stats["regions"] += len(regions)
    return out_pages, stats


def pages_to_pdf(pages: List[bytes]) -> bytes:
    from PIL import Image
    imgs = []
    for p in pages:
        im = Image.open(io.BytesIO(p))
        imgs.append(im.convert("RGB") if im.mode != "RGB" else im)
    buf = io.BytesIO()
    imgs[0].save(buf, format="PDF", save_all=True, append_images=imgs[1:])
    return buf.getvalue()


# ------------------------------------------------------------------ pipeline

def clone_document(path: Path, translate_to: Optional[str] = None):
    """Full pipeline. Returns (pages, stats)."""
    pages_out = []
    stats = {"pages": 0, "images": 0, "tables": 0}
    for png in page_images(path):
        blocks = read_layout(png)
        if not blocks:
            continue
        crops = crop_regions(png, blocks)
        if translate_to:
            blocks = translate_blocks(blocks, translate_to)
        pages_out.append((blocks, crops))
        stats["pages"] += 1
        stats["images"] += len(crops)
        stats["tables"] += sum(1 for b in blocks if b.get("type") == "table")
    return pages_out, stats
