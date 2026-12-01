"""
Shared ReportLab plumbing for the two documentation PDFs.

We deliberately keep the markdown parser tiny — supporting just the subset of
markdown the chapter authors actually use:
  - # / ## / ### headings
  - paragraphs separated by blank lines
  - - / * bulleted lists
  - 1. / 2. numbered lists
  - **bold** and *italic* inline
  - `inline code`
  - > blockquotes
  - ```fenced code blocks```
  - [SCREENSHOT: filename.png | optional caption] placeholders
  - [DIAGRAM: filename.png | optional caption] placeholders
  - [BREAK] page break marker

If a referenced image file doesn't exist yet, we render a labelled placeholder
box so the doc still builds for review.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable, List, Optional

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    BaseDocTemplate, Flowable, Frame, Image, PageBreak, PageTemplate, Paragraph,
    Preformatted, Spacer, Table, TableStyle,
)

BRAND = colors.HexColor("#2563eb")
SLATE_900 = colors.HexColor("#0f172a")
SLATE_700 = colors.HexColor("#334155")
SLATE_500 = colors.HexColor("#64748b")
SLATE_300 = colors.HexColor("#cbd5e1")
SLATE_200 = colors.HexColor("#e2e8f0")
SLATE_100 = colors.HexColor("#f1f5f9")
SLATE_50  = colors.HexColor("#f8fafc")


def styles() -> dict:
    base = getSampleStyleSheet()
    return {
        "title":   ParagraphStyle("Title",   parent=base["Title"],   fontSize=26, leading=30, textColor=SLATE_900, spaceAfter=6),
        "lead":    ParagraphStyle("Lead",    parent=base["Normal"],  fontSize=11, leading=15, textColor=SLATE_500, spaceAfter=20),
        "h1":      ParagraphStyle("H1",      parent=base["Heading1"], fontSize=18, leading=22, textColor=SLATE_900, spaceBefore=18, spaceAfter=8, fontName="Helvetica-Bold"),
        "h2":      ParagraphStyle("H2",      parent=base["Heading2"], fontSize=14, leading=18, textColor=BRAND,     spaceBefore=14, spaceAfter=6, fontName="Helvetica-Bold"),
        "h3":      ParagraphStyle("H3",      parent=base["Heading3"], fontSize=11.5, leading=15, textColor=SLATE_700, spaceBefore=10, spaceAfter=4, fontName="Helvetica-Bold"),
        "body":    ParagraphStyle("Body",    parent=base["Normal"],  fontSize=10, leading=14, textColor=SLATE_700, spaceAfter=6),
        "small":   ParagraphStyle("Small",   parent=base["Normal"],  fontSize=8.5, leading=12, textColor=SLATE_500, spaceAfter=4),
        "caption": ParagraphStyle("Caption", parent=base["Normal"],  fontSize=8.5, leading=12, textColor=SLATE_500, spaceAfter=10, alignment=TA_LEFT),
        "quote":   ParagraphStyle("Quote",   parent=base["Normal"],  fontSize=10, leading=14, textColor=SLATE_500, leftIndent=10, fontName="Helvetica-Oblique"),
        "code":    ParagraphStyle("Code",    parent=base["Normal"],  fontSize=8.5, leading=12, textColor=SLATE_900, fontName="Courier"),
        "bullet":  ParagraphStyle("Bullet",  parent=base["Normal"],  fontSize=10, leading=14, textColor=SLATE_700, leftIndent=14, bulletIndent=2),
    }


class PlaceholderBox(Flowable):
    """A grey dashed box used when a referenced image file doesn't exist yet."""
    def __init__(self, label: str, width: float = 170 * mm, height: float = 70 * mm):
        super().__init__()
        self.label = label
        self.width = width
        self.height = height

    def wrap(self, *_):
        return self.width, self.height

    def draw(self):
        c = self.canv
        c.setStrokeColor(SLATE_300)
        c.setDash(3, 3)
        c.setFillColor(SLATE_50)
        c.rect(0, 0, self.width, self.height, stroke=1, fill=1)
        c.setDash()
        c.setFont("Helvetica-Bold", 10)
        c.setFillColor(SLATE_500)
        c.drawCentredString(self.width / 2, self.height / 2 + 4, "Screenshot placeholder")
        c.setFont("Helvetica", 9)
        c.drawCentredString(self.width / 2, self.height / 2 - 10, self.label[:70])


# ----------------------------------------------------------- markdown parser

_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+)$")
_BULLET_RE = re.compile(r"^[\-\*]\s+(.+)$")
_NUMBERED_RE = re.compile(r"^(\d+)\.\s+(.+)$")
_QUOTE_RE = re.compile(r"^>\s?(.*)$")
_SCREENSHOT_RE = re.compile(r"^\[SCREENSHOT:\s*([^\]|]+?)(?:\s*\|\s*(.+?))?\s*\]$", re.IGNORECASE)
_DIAGRAM_RE = re.compile(r"^\[DIAGRAM:\s*([^\]|]+?)(?:\s*\|\s*(.+?))?\s*\]$", re.IGNORECASE)
_BREAK_RE = re.compile(r"^\[BREAK\]$", re.IGNORECASE)


def _inline(text: str) -> str:
    # ReportLab Paragraph understands a tiny HTML subset.
    text = (text
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;"))
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"(?<!\*)\*([^*]+?)\*(?!\*)", r"<i>\1</i>", text)
    text = re.sub(r"`([^`]+)`", r'<font face="Courier">\1</font>', text)
    return text


def parse_markdown(md_text: str, assets_root: Path, s: dict) -> List:
    """Convert markdown to ReportLab Flowables."""
    flow: List = []
    lines = md_text.splitlines()
    i = 0
    n = len(lines)

    def _flush_paragraph(buf: List[str]) -> None:
        if not buf:
            return
        flow.append(Paragraph(_inline(" ".join(buf).strip()), s["body"]))

    para_buf: List[str] = []

    while i < n:
        line = lines[i].rstrip()
        # Blank line ends paragraph
        if not line.strip():
            _flush_paragraph(para_buf); para_buf = []
            i += 1
            continue

        # Headings
        m = _HEADING_RE.match(line)
        if m:
            _flush_paragraph(para_buf); para_buf = []
            level = len(m.group(1))
            text = _inline(m.group(2))
            flow.append(Paragraph(text, s[f"h{min(level, 3)}"]))
            i += 1
            continue

        # Page break
        if _BREAK_RE.match(line.strip()):
            _flush_paragraph(para_buf); para_buf = []
            flow.append(PageBreak())
            i += 1
            continue

        # Screenshot / diagram placeholders
        m = _SCREENSHOT_RE.match(line.strip()) or _DIAGRAM_RE.match(line.strip())
        if m:
            _flush_paragraph(para_buf); para_buf = []
            fname, caption = m.group(1).strip(), (m.group(2) or "").strip()
            subdir = "screenshots" if line.strip().lower().startswith("[screenshot") else "diagrams"
            path = assets_root / subdir / fname
            if path.exists():
                try:
                    img = Image(str(path))
                    # Scale to page width while keeping aspect ratio
                    max_w = 170 * mm
                    if img.imageWidth > max_w:
                        scale = max_w / img.imageWidth
                        img.drawWidth = max_w
                        img.drawHeight = img.imageHeight * scale
                    flow.append(img)
                except Exception:
                    flow.append(PlaceholderBox(label=f"{fname} (failed to load)"))
            else:
                flow.append(PlaceholderBox(label=fname + (f" — {caption}" if caption else "")))
            if caption:
                flow.append(Paragraph(_inline(caption), s["caption"]))
            else:
                flow.append(Spacer(1, 8))
            i += 1
            continue

        # Fenced code block — use Preformatted directly so ReportLab can
        # split long blocks across pages (Table cells can't split).
        if line.startswith("```"):
            _flush_paragraph(para_buf); para_buf = []
            i += 1
            code_lines: List[str] = []
            while i < n and not lines[i].startswith("```"):
                code_lines.append(lines[i])
                i += 1
            i += 1  # skip closing fence
            block = "\n".join(code_lines)
            flow.append(Preformatted(block, s["code"]))
            flow.append(Spacer(1, 6))
            continue

        # Bulleted list
        if _BULLET_RE.match(line):
            _flush_paragraph(para_buf); para_buf = []
            items: List[str] = []
            while i < n:
                m = _BULLET_RE.match(lines[i].rstrip())
                if not m:
                    break
                items.append(m.group(1))
                i += 1
            for item in items:
                flow.append(Paragraph("• " + _inline(item), s["bullet"]))
            continue

        # Numbered list
        if _NUMBERED_RE.match(line):
            _flush_paragraph(para_buf); para_buf = []
            num = 1
            while i < n:
                m = _NUMBERED_RE.match(lines[i].rstrip())
                if not m:
                    break
                flow.append(Paragraph(f"{num}. " + _inline(m.group(2)), s["bullet"]))
                num += 1
                i += 1
            continue

        # Block quote
        m = _QUOTE_RE.match(line)
        if m:
            _flush_paragraph(para_buf); para_buf = []
            quote_buf: List[str] = []
            while i < n:
                m2 = _QUOTE_RE.match(lines[i].rstrip())
                if not m2:
                    break
                quote_buf.append(m2.group(1))
                i += 1
            flow.append(Paragraph(_inline(" ".join(quote_buf).strip()), s["quote"]))
            continue

        # Plain paragraph line
        para_buf.append(line)
        i += 1

    _flush_paragraph(para_buf)
    return flow


# ----------------------------------------------------------- doc renderer

def render_doc(
    title: str,
    subtitle: str,
    chapter_paths: Iterable[Path],
    assets_root: Path,
    output_path: Path,
) -> None:
    s = styles()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc = BaseDocTemplate(
        str(output_path),
        pagesize=A4,
        leftMargin=18 * mm, rightMargin=18 * mm,
        topMargin=22 * mm, bottomMargin=20 * mm,
        title=title,
    )
    frame = Frame(doc.leftMargin, doc.bottomMargin, doc.width, doc.height, id="frame")

    def _on_page(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(SLATE_500)
        canvas.drawString(18 * mm, A4[1] - 14 * mm, title)
        canvas.drawRightString(A4[0] - 18 * mm, A4[1] - 14 * mm, "Catalyst Legal AI")
        canvas.setStrokeColor(SLATE_200)
        canvas.line(18 * mm, A4[1] - 16 * mm, A4[0] - 18 * mm, A4[1] - 16 * mm)
        canvas.line(18 * mm, 14 * mm, A4[0] - 18 * mm, 14 * mm)
        canvas.drawRightString(A4[0] - 18 * mm, 9 * mm, f"Page {doc.page}")
        canvas.restoreState()

    doc.addPageTemplates(PageTemplate(id="main", frames=frame, onPage=_on_page))

    flow: List = []
    flow.append(Paragraph(title, s["title"]))
    flow.append(Paragraph(subtitle, s["lead"]))

    for cp in chapter_paths:
        if not cp.exists():
            continue
        flow.append(PageBreak())
        md = cp.read_text(encoding="utf-8")
        flow.extend(parse_markdown(md, assets_root=assets_root, s=s))

    doc.build(flow)
