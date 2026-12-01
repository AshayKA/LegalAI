"""
PDF report builder using ReportLab.

Turns a LegalAnalysis + the source Document's metadata into a polished
multi-page PDF: cover, risk meter, executive summary, parties, dates,
financial terms, clauses, red flags, recommendations, questions, and a
disclaimer footer.

Visual style matches the in-app result page: clean white background,
blue accent (#2563eb), slate-grey neutrals, red callouts for flags.

Uses only ReportLab primitives — no emojis, no external icon assets. Section
markers use small coloured squares + bold headings instead.
"""
from __future__ import annotations

import io
import logging
import os
from datetime import datetime
from typing import List, Optional

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    BaseDocTemplate, Flowable, Frame, KeepTogether, PageBreak, PageTemplate,
    Paragraph, Spacer, Table, TableStyle,
)

from ..analysis.schema import LegalAnalysis

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------- fonts
# Default fonts are Helvetica — fine for English but they don't cover
# Devanagari (Hindi) or Kannada. Register Nirmala UI (ships with Windows)
# as a fallback for Indic scripts. Other OSes: fall back silently to
# Helvetica; the script characters will render as boxes — better than
# crashing.
_FONT_NORMAL = "Helvetica"
_FONT_BOLD = "Helvetica-Bold"
_FONT_OBLIQUE = "Helvetica-Oblique"
_INDIC_FONT_REGISTERED = False


_FONTS_DIR = os.path.join(os.path.dirname(__file__), "fonts")
_INDIC_REGISTERED = set()  # languages we've already registered fonts for


def _register_indic_font(language: str) -> None:
    """Register the Noto font for the requested language. Idempotent."""
    global _FONT_NORMAL, _FONT_BOLD, _FONT_OBLIQUE

    # English uses Helvetica — nothing to do.
    if language == "en":
        _FONT_NORMAL = "Helvetica"
        _FONT_BOLD = "Helvetica-Bold"
        _FONT_OBLIQUE = "Helvetica-Oblique"
        return

    if language == "hi":
        font_path = os.path.join(_FONTS_DIR, "NotoSansDevanagari-Regular.ttf")
        name = "NotoSansDevanagari"
    elif language == "kn":
        font_path = os.path.join(_FONTS_DIR, "NotoSansKannada-Regular.ttf")
        name = "NotoSansKannada"
    else:
        return

    if language not in _INDIC_REGISTERED:
        if not os.path.exists(font_path):
            logger.warning(
                "Indic font missing: %s. Indic text will render as boxes.",
                font_path,
            )
            return
        try:
            pdfmetrics.registerFont(TTFont(name, font_path))
            _INDIC_REGISTERED.add(language)
            logger.info("Registered %s for language=%s", name, language)
        except Exception as e:
            logger.warning("Could not register %s: %s", name, e)
            return

    _FONT_NORMAL = name
    _FONT_BOLD = name      # Noto variable fonts cover bold via wght axis;
    _FONT_OBLIQUE = name   # ReportLab uses a single weight per registered name.


BRAND = colors.HexColor("#2563eb")
SLATE_900 = colors.HexColor("#0f172a")
SLATE_700 = colors.HexColor("#334155")
SLATE_500 = colors.HexColor("#64748b")
SLATE_200 = colors.HexColor("#e2e8f0")
SLATE_100 = colors.HexColor("#f1f5f9")
SLATE_50  = colors.HexColor("#f8fafc")
RED_700   = colors.HexColor("#b91c1c")
RED_50    = colors.HexColor("#fef2f2")
AMBER_700 = colors.HexColor("#b45309")
AMBER_50  = colors.HexColor("#fffbeb")
EMERALD_700 = colors.HexColor("#047857")
EMERALD_50  = colors.HexColor("#ecfdf5")


def _risk_palette(level: str) -> tuple[colors.Color, colors.Color]:
    return {
        "Low":     (EMERALD_700, EMERALD_50),
        "Medium":  (AMBER_700,  AMBER_50),
        "High":    (RED_700,    RED_50),
    }.get(level, (SLATE_700, SLATE_100))


class RiskBar(Flowable):
    """A simple horizontal risk meter bar."""
    def __init__(self, score: int, color: colors.Color, width: float = 160 * mm, height: float = 6):
        super().__init__()
        self.score = max(0, min(100, int(score or 0)))
        self.color = color
        self.width = width
        self.height = height

    def wrap(self, *_):
        return self.width, self.height

    def draw(self):
        c = self.canv
        c.setFillColor(SLATE_100)
        c.roundRect(0, 0, self.width, self.height, self.height / 2, stroke=0, fill=1)
        c.setFillColor(self.color)
        c.roundRect(0, 0, self.width * (self.score / 100.0), self.height,
                    self.height / 2, stroke=0, fill=1)


def _styles():
    base = getSampleStyleSheet()
    s = {
        "title": ParagraphStyle(
            "Title", parent=base["Title"],
            fontSize=22, leading=26, textColor=SLATE_900, spaceAfter=4,
            fontName=_FONT_BOLD,
        ),
        "subtitle": ParagraphStyle(
            "Subtitle", parent=base["Normal"],
            fontSize=10, leading=14, textColor=SLATE_500, spaceAfter=18,
            fontName=_FONT_NORMAL,
        ),
        "h2": ParagraphStyle(
            "H2", parent=base["Heading2"],
            fontSize=12, leading=16, textColor=BRAND,
            spaceBefore=16, spaceAfter=6,
            fontName=_FONT_BOLD,
        ),
        "body": ParagraphStyle(
            "Body", parent=base["Normal"],
            fontSize=10, leading=14, textColor=SLATE_700, spaceAfter=6,
            fontName=_FONT_NORMAL,
        ),
        "small": ParagraphStyle(
            "Small", parent=base["Normal"],
            fontSize=8.5, leading=12, textColor=SLATE_500, spaceAfter=4,
            fontName=_FONT_NORMAL,
        ),
        "kv_key": ParagraphStyle(
            "KvKey", parent=base["Normal"],
            fontSize=9.5, leading=13, textColor=SLATE_500,
            fontName=_FONT_NORMAL,
        ),
        "kv_val": ParagraphStyle(
            "KvVal", parent=base["Normal"],
            fontSize=9.5, leading=13, textColor=SLATE_900,
            fontName=_FONT_BOLD,
        ),
        "flag_title": ParagraphStyle(
            "FlagTitle", parent=base["Normal"],
            fontSize=10, leading=13, textColor=RED_700,
            fontName=_FONT_BOLD,
        ),
        "flag_body": ParagraphStyle(
            "FlagBody", parent=base["Normal"],
            fontSize=9.5, leading=13, textColor=SLATE_700,
            fontName=_FONT_NORMAL,
        ),
        "quote": ParagraphStyle(
            "Quote", parent=base["Normal"],
            fontSize=9, leading=12, textColor=SLATE_500,
            leftIndent=8, fontName=_FONT_OBLIQUE,
        ),
        "disclaimer": ParagraphStyle(
            "Disclaimer", parent=base["Normal"],
            fontSize=8, leading=11, textColor=SLATE_500, alignment=TA_LEFT,
            fontName=_FONT_NORMAL,
        ),
    }
    return s


def _kv_table(rows: List[tuple[str, str]]) -> Table:
    data = [
        [Paragraph(k, _styles()["kv_key"]), Paragraph(str(v) if v else "—", _styles()["kv_val"])]
        for k, v in rows
    ]
    t = Table(data, colWidths=[55 * mm, None])
    t.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEBELOW", (0, 0), (-1, -2), 0.4, SLATE_200),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
    ]))
    return t


def _section_header(text: str, styles) -> Paragraph:
    return Paragraph(f"<b>{text}</b>", styles["h2"])


def _on_page(canvas, doc):
    # Header rule
    canvas.saveState()
    canvas.setStrokeColor(SLATE_200)
    canvas.setLineWidth(0.5)
    canvas.line(15 * mm, A4[1] - 18 * mm, A4[0] - 15 * mm, A4[1] - 18 * mm)
    canvas.setFont(_FONT_NORMAL, 8)
    canvas.setFillColor(SLATE_500)
    canvas.drawString(15 * mm, A4[1] - 14 * mm, "Catalyst Legal AI — Analysis Report")
    canvas.drawRightString(A4[0] - 15 * mm, A4[1] - 14 * mm, datetime.utcnow().strftime("%Y-%m-%d"))
    # Footer
    canvas.line(15 * mm, 14 * mm, A4[0] - 15 * mm, 14 * mm)
    canvas.drawString(
        15 * mm, 9 * mm,
        "For informational purposes only. Not a substitute for professional legal advice.",
    )
    canvas.drawRightString(A4[0] - 15 * mm, 9 * mm, f"Page {doc.page}")
    canvas.restoreState()


def build_report_pdf(
    analysis: LegalAnalysis,
    *,
    title: str,
    document_type: Optional[str] = None,
    uploaded_at: Optional[str] = None,
    pages: int = 0,
    language: str = "en",
) -> bytes:
    """Render the report and return raw PDF bytes."""
    _register_indic_font(language)
    styles = _styles()

    buf = io.BytesIO()
    doc = BaseDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=15 * mm, rightMargin=15 * mm,
        topMargin=22 * mm, bottomMargin=18 * mm,
        title=f"Analysis — {title}",
    )
    frame = Frame(
        doc.leftMargin, doc.bottomMargin,
        doc.width, doc.height,
        id="normal",
    )
    doc.addPageTemplates(PageTemplate(id="main", frames=frame, onPage=_on_page))

    story: List = []

    # ----------------------------------------------------------- Cover block
    story.append(Paragraph(title, styles["title"]))
    sub_bits = []
    if document_type:
        sub_bits.append(document_type)
    if pages:
        sub_bits.append(f"{pages} page" + ("s" if pages != 1 else ""))
    if uploaded_at:
        sub_bits.append(f"Uploaded {uploaded_at}")
    story.append(Paragraph("  •  ".join(sub_bits) if sub_bits else "Document analysis", styles["subtitle"]))

    # --------------------------------------------------------- Risk meter
    risk_fg, risk_bg = _risk_palette(analysis.risk.level)
    risk_table = Table(
        [[
            Paragraph(f"<b>Overall risk</b>", styles["body"]),
            Paragraph(
                f"<font color='{risk_fg.hexval()}'><b>{analysis.risk.level}</b></font>"
                f" — {analysis.risk.score}/100",
                styles["body"],
            ),
        ]],
        colWidths=[None, 60 * mm],
    )
    risk_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), risk_bg),
        ("BOX", (0, 0), (-1, -1), 0.4, SLATE_200),
        ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    story.append(risk_table)
    story.append(Spacer(1, 4))
    story.append(RiskBar(analysis.risk.score, risk_fg))
    story.append(Spacer(1, 6))
    story.append(Paragraph(analysis.risk.rationale or "", styles["small"]))

    # ------------------------------------------------------ Executive summary
    story.append(_section_header("Executive summary", styles))
    story.append(Paragraph(analysis.executive_summary, styles["body"]))
    story.append(Paragraph(f"<b>Purpose.</b> {analysis.purpose}", styles["small"]))

    # ------------------------------------------------------------ Red flags
    if analysis.red_flags:
        story.append(_section_header("Red flags", styles))
        for f in analysis.red_flags:
            sev_fg, sev_bg = _risk_palette(f.severity)
            flag_table = Table(
                [[Paragraph(f.title, styles["flag_title"])],
                 [Paragraph(f.description, styles["flag_body"])],
                 [Paragraph(
                    f"<font color='{sev_fg.hexval()}'>{f.severity} severity</font>"
                    + (f" &nbsp;•&nbsp; page {f.page}" if f.page else ""),
                    styles["small"],
                 )]],
                colWidths=[None],
            )
            flag_table.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, -1), RED_50),
                ("BOX", (0, 0), (-1, -1), 0.4, RED_700),
                ("LEFTPADDING", (0, 0), (-1, -1), 10),
                ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]))
            story.append(KeepTogether(flag_table))
            story.append(Spacer(1, 6))

    # ------------------------------------------------------------- Parties
    if analysis.parties:
        story.append(_section_header("Parties", styles))
        story.append(_kv_table([(p.name, p.role) for p in analysis.parties]))

    # ----------------------------------------------------- Important dates
    if analysis.important_dates:
        story.append(_section_header("Important dates", styles))
        story.append(_kv_table([
            (d.label, d.value + (f" (p. {d.page})" if d.page else ""))
            for d in analysis.important_dates
        ]))

    # ----------------------------------------------------- Financial terms
    if analysis.financial_terms:
        story.append(_section_header("Financial terms", styles))
        story.append(_kv_table([
            (
                f.label,
                f"{f.amount}"
                + (f" — {f.notes}" if f.notes else "")
                + (f" (p. {f.page})" if f.page else ""),
            )
            for f in analysis.financial_terms
        ]))

    # ------------------------------------------------------------- Clauses
    clauses = [
        ("Termination",          analysis.termination),
        ("Renewal",              analysis.renewal),
        ("Liability & Indemnity", analysis.liability),
        ("Confidentiality",      analysis.confidentiality),
    ]
    other = [(c.name, c) for c in analysis.other_clauses]
    has_any = any(c for _, c in clauses) or other
    if has_any:
        story.append(_section_header("Clauses", styles))
        for name, c in clauses + other:
            if not c:
                continue
            story.append(Paragraph(
                f"<b>{name}</b>" + (f" &nbsp;<font color='{SLATE_500.hexval()}'>(p. {c.page})</font>" if c.page else ""),
                styles["body"],
            ))
            story.append(Paragraph(c.summary or "", styles["body"]))
            if c.excerpt:
                story.append(Paragraph(f'"{c.excerpt}"', styles["quote"]))
            story.append(Spacer(1, 4))

    # ------------------------------------- Recommendations + questions
    if analysis.recommendations:
        story.append(_section_header("Recommendations", styles))
        for r in analysis.recommendations:
            story.append(Paragraph(f"• {r}", styles["body"]))

    if analysis.recommended_questions:
        story.append(_section_header("Recommended questions", styles))
        for q in analysis.recommended_questions:
            story.append(Paragraph(f"• {q}", styles["body"]))

    if analysis.notes:
        story.append(Spacer(1, 8))
        story.append(Paragraph(analysis.notes, styles["small"]))

    story.append(Spacer(1, 12))
    story.append(Paragraph(
        "<b>Disclaimer.</b> This report was generated by Catalyst Legal AI from "
        "the uploaded document. It is provided for informational purposes only "
        "and does not constitute legal advice. Please consult a qualified lawyer "
        "before making decisions based on this analysis.",
        styles["disclaimer"],
    ))

    doc.build(story)
    return buf.getvalue()
