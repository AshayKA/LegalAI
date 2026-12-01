"""
Vault intake extraction — read the text WITHOUT paying for AI wherever possible.

The rule: a file that already carries its own text (PDF text layer, Word,
PowerPoint, Excel, CSV, plain text) is read locally and costs the customer
nothing. Only pixels — photographs, and scanned PDF pages with no text layer —
are sent to the vision model, and only those pages are billed.

`extract()` returns the text plus a page count and, importantly, `ocr_pages`:
the number of pages that actually needed the AI. Billing is driven by that
number, so a 200-page text PDF is free to file while a 3-photo passport scan
costs 3 pages' worth.
"""
from __future__ import annotations

import csv
import io
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional

logger = logging.getLogger(__name__)

# Extensions we can read locally, grouped by how they are handled.
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".heic"}
PDF_EXT = {".pdf"}
WORD_EXT = {".docx"}
SLIDE_EXT = {".pptx"}
SHEET_EXT = {".xlsx", ".xlsm"}
TEXT_EXT = {".txt", ".md", ".csv", ".tsv", ".log", ".json", ".rtf"}
SUPPORTED_EXT = IMAGE_EXT | PDF_EXT | WORD_EXT | SLIDE_EXT | SHEET_EXT | TEXT_EXT

# Legacy binary Office formats have no pure-Python reader here; tell the user
# plainly instead of failing with a stack trace.
LEGACY_EXT = {".doc": "Word 97-2003", ".ppt": "PowerPoint 97-2003",
              ".xls": "Excel 97-2003", ".pages": "Apple Pages",
              ".key": "Apple Keynote", ".numbers": "Apple Numbers"}

# A PDF page with fewer real characters than this is treated as scanned.
MIN_TEXT_PER_PAGE = 40

MIME_BY_EXT = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xlsm": "application/vnd.ms-excel.sheet.macroEnabled.12",
    ".csv": "text/csv", ".tsv": "text/tab-separated-values",
    ".txt": "text/plain", ".md": "text/markdown", ".log": "text/plain",
    ".json": "application/json", ".rtf": "application/rtf",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".webp": "image/webp", ".bmp": "image/bmp", ".tif": "image/tiff",
    ".tiff": "image/tiff", ".heic": "image/heic",
}


class UnsupportedFile(Exception):
    """Raised with a sentence we are happy to show the customer."""


@dataclass
class Extracted:
    text: str = ""
    pages: int = 1
    ocr_pages: int = 0                       # pages that cost AI tokens
    source: str = "text"                     # text | ocr | mixed | none
    kind: str = "document"                   # document | slides | sheet | image | pdf
    page_images: List[bytes] = field(default_factory=list)  # only for photo capture
    truncated: bool = False                  # hit the page limit

    @property
    def billable(self) -> bool:
        return self.ocr_pages > 0


def mime_for(name: str) -> str:
    return MIME_BY_EXT.get(Path(name).suffix.lower(), "application/octet-stream")


def check_supported(name: str) -> str:
    """Validate an upload's extension. Returns the lowercase extension."""
    ext = Path(name).suffix.lower()
    if ext in SUPPORTED_EXT:
        return ext
    if ext in LEGACY_EXT:
        raise UnsupportedFile(
            f"“{name}” is an old {LEGACY_EXT[ext]} file. Please save it as "
            f"{ext.replace('.', '.').upper()}X or PDF and upload again.")
    raise UnsupportedFile(
        f"“{name}” is not a document we can file. Use PDF, Word, PowerPoint, "
        f"Excel, text or a photo.")


# --------------------------------------------------------------------- readers

def _clean(s: str) -> str:
    return "\n".join(ln.rstrip() for ln in (s or "").splitlines() if ln.strip())


def _read_docx(data: bytes) -> str:
    import docx
    d = docx.Document(io.BytesIO(data))
    parts = [p.text for p in d.paragraphs]
    for t in d.tables:
        for row in t.rows:
            cells = [c.text.strip() for c in row.cells]
            if any(cells):
                parts.append(" | ".join(cells))
    return _clean("\n".join(parts))


def _read_pptx(data: bytes) -> tuple[str, int]:
    from pptx import Presentation
    prs = Presentation(io.BytesIO(data))
    slides = list(prs.slides)
    parts: List[str] = []
    for i, slide in enumerate(slides, 1):
        chunk = [f"--- Slide {i} ---"]
        for shape in slide.shapes:
            if shape.has_text_frame and shape.text_frame.text.strip():
                chunk.append(shape.text_frame.text)
            if getattr(shape, "has_table", False):
                for row in shape.table.rows:
                    cells = [c.text.strip() for c in row.cells]
                    if any(cells):
                        chunk.append(" | ".join(cells))
        try:
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame.text.strip():
                chunk.append("[Notes] " + slide.notes_slide.notes_text_frame.text)
        except Exception:
            pass
        if len(chunk) > 1:
            parts.append("\n".join(chunk))
    return _clean("\n\n".join(parts)), max(1, len(slides))


def _read_xlsx(data: bytes) -> tuple[str, int]:
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    parts: List[str] = []
    sheets = wb.sheetnames
    for name in sheets:
        ws = wb[name]
        parts.append(f"--- Sheet: {name} ---")
        for r, row in enumerate(ws.iter_rows(values_only=True)):
            if r >= 500:                      # enough to classify; not a data dump
                parts.append("… (further rows not indexed)")
                break
            vals = ["" if v is None else str(v) for v in row]
            if any(v.strip() for v in vals):
                parts.append(" | ".join(vals))
    try:
        wb.close()
    except Exception:
        pass
    return _clean("\n".join(parts)), max(1, len(sheets))


def _read_text(data: bytes, ext: str) -> str:
    try:
        s = data.decode("utf-8")
    except UnicodeDecodeError:
        s = data.decode("latin-1", errors="replace")
    if ext in (".csv", ".tsv"):
        delim = "\t" if ext == ".tsv" else ","
        try:
            rows = list(csv.reader(io.StringIO(s), delimiter=delim))
            return _clean("\n".join(" | ".join(r) for r in rows[:500]))
        except csv.Error:
            pass
    if ext == ".rtf":
        import re
        s = re.sub(r"\\'[0-9a-fA-F]{2}|\\[a-zA-Z]+-?\d*\s?|[{}]", " ", s)
    return _clean(s)


def _read_pdf(data: bytes, max_pages: int, ocr_budget: int,
              ocr: Optional[Callable[[bytes, str], str]],
              on_page: Optional[Callable[[int, int, bool], None]]) -> Extracted:
    """Text layer first; only pages without one are sent to the vision model."""
    import fitz
    out = Extracted(kind="pdf")
    chunks: List[str] = []
    scanned = 0
    with fitz.open(stream=data, filetype="pdf") as doc:
        total = doc.page_count
        out.truncated = total > max_pages
        count = min(total, max_pages)
        out.pages = count
        for i in range(count):
            page = doc[i]
            txt = (page.get_text() or "").strip()
            if len(txt) >= MIN_TEXT_PER_PAGE:
                chunks.append(txt)
                if on_page:
                    on_page(i + 1, count, False)
                continue
            # No usable text layer on this page — it is a scan.
            scanned += 1
            if not ocr or scanned > ocr_budget:
                continue
            if on_page:
                on_page(i + 1, count, True)
            try:
                png = page.get_pixmap(matrix=fitz.Matrix(200 / 72, 200 / 72),
                                      alpha=False).tobytes("png")
                got = ocr(png, "image/png")
            except Exception:
                logger.exception("Vault: OCR failed on PDF page %d", i + 1)
                got = ""
            out.ocr_pages += 1
            if got:
                chunks.append(got)
    out.text = _clean("\n\n".join(chunks))
    if out.ocr_pages and len(chunks) > out.ocr_pages:
        out.source = "mixed"
    elif out.ocr_pages:
        out.source = "ocr"
    elif out.text:
        out.source = "text"
    else:
        out.source = "none"
    return out


# ---------------------------------------------------------------------- public

def probe(name: str, data: bytes, *, max_pages: int = 100) -> tuple[int, int]:
    """How many pages, and how many of them will need the AI — WITHOUT calling it.

    Reading a PDF's text layer is free, so the exact bill can be shown and the
    wallet checked before a single token is spent.
    """
    ext = check_supported(name)
    if ext in IMAGE_EXT:
        return 1, 1
    if ext in PDF_EXT:
        import fitz
        with fitz.open(stream=data, filetype="pdf") as doc:
            count = min(doc.page_count, max_pages)
            scanned = sum(
                1 for i in range(count)
                if len((doc[i].get_text() or "").strip()) < MIN_TEXT_PER_PAGE)
        return count, scanned
    if ext in SLIDE_EXT:
        try:
            from pptx import Presentation
            return max(1, len(Presentation(io.BytesIO(data)).slides)), 0
        except Exception:
            return 1, 0
    return 1, 0


def extract(name: str, data: bytes, *, max_pages: int = 100, ocr_budget: int = 30,
            ocr: Optional[Callable[[bytes, str], str]] = None,
            on_page: Optional[Callable[[int, int, bool], None]] = None) -> Extracted:
    """Read a file's text, using the AI only where there is no other way.

    `ocr(png_bytes, mime) -> text` is injected so this module stays free of any
    vision/billing dependency. `on_page(n, total, needs_ai)` reports progress.
    """
    ext = check_supported(name)

    if ext in PDF_EXT:
        return _read_pdf(data, max_pages, ocr_budget, ocr, on_page)

    if ext in IMAGE_EXT:
        out = Extracted(kind="image", pages=1, page_images=[data])
        if ocr:
            if on_page:
                on_page(1, 1, True)
            try:
                out.text = _clean(ocr(data, MIME_BY_EXT.get(ext, "image/jpeg")))
            except Exception:
                logger.exception("Vault: OCR failed on image %s", name)
            out.ocr_pages = 1
        out.source = "ocr" if out.text else "none"
        return out

    try:
        if ext in WORD_EXT:
            out = Extracted(kind="document", text=_read_docx(data))
        elif ext in SLIDE_EXT:
            text, n = _read_pptx(data)
            out = Extracted(kind="slides", text=text, pages=n)
        elif ext in SHEET_EXT:
            text, n = _read_xlsx(data)
            out = Extracted(kind="sheet", text=text, pages=n)
        else:
            out = Extracted(kind="document", text=_read_text(data, ext))
    except UnsupportedFile:
        raise
    except Exception as e:
        logger.exception("Vault: local extraction failed for %s", name)
        raise UnsupportedFile(
            f"“{name}” could not be opened — it may be password-protected or "
            f"damaged.") from e

    out.source = "text" if out.text else "none"
    if out.pages > max_pages:
        out.pages, out.truncated = max_pages, True
    return out
