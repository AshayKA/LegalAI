"""
Document text extractor.

Supports: PDF (PyMuPDF primary, pdfplumber fallback), DOCX (python-docx),
and image files (jpg/png) which always go through OCR.

If extracted text on a PDF page is shorter than `ocr_min_text_length`, that
specific page is re-extracted via OCR. This handles mixed PDFs where some
pages are real text and some are scanned images.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import List, Optional, Tuple

from .models import PageText
from .ocr import ocr_image, ocr_pdf

logger = logging.getLogger(__name__)


SUPPORTED_PDF = {".pdf"}
SUPPORTED_DOCX = {".docx"}
SUPPORTED_IMAGE = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp"}
SUPPORTED_ALL = SUPPORTED_PDF | SUPPORTED_DOCX | SUPPORTED_IMAGE


class ExtractionError(Exception):
    pass


class DocumentExtractor:
    """Extract page-by-page text from PDF, DOCX, or image files."""

    def __init__(
        self,
        use_ocr_fallback: bool = True,
        ocr_min_text_length: int = 50,
    ):
        self.use_ocr_fallback = use_ocr_fallback
        self.ocr_min_text_length = ocr_min_text_length

    def extract(self, file_path: str | Path) -> Tuple[List[PageText], bool]:
        """
        Extract text from a file.

        Returns:
            (pages, used_ocr) — list of PageText and a bool indicating whether
            OCR was used at any point during extraction.
        """
        path = Path(file_path)
        if not path.exists():
            raise ExtractionError(f"File not found: {path}")

        ext = path.suffix.lower()
        if ext not in SUPPORTED_ALL:
            raise ExtractionError(
                f"Unsupported file type: {ext}. "
                f"Supported: {sorted(SUPPORTED_ALL)}"
            )

        if ext in SUPPORTED_PDF:
            return self._extract_pdf(path)
        if ext in SUPPORTED_DOCX:
            return self._extract_docx(path), False
        if ext in SUPPORTED_IMAGE:
            pages = ocr_image(path)
            return pages, True
        # Unreachable due to early validation above
        raise ExtractionError(f"Dispatcher fell through for ext {ext}")

    # ------------------------------------------------------------------ PDF

    def _extract_pdf(self, path: Path) -> Tuple[List[PageText], bool]:
        """Extract PDF with PyMuPDF, fall back to pdfplumber, then OCR per-page."""
        pages = self._extract_pymupdf(path)
        if not pages:
            logger.info("PyMuPDF returned no pages, trying pdfplumber: %s", path)
            pages = self._extract_pdfplumber(path)

        used_ocr = False
        if self.use_ocr_fallback:
            # If the entire doc came back empty, OCR the whole thing.
            if not pages:
                logger.info("Both PDF extractors empty, running OCR: %s", path)
                ocr_pages = ocr_pdf(path)
                if ocr_pages:
                    used_ocr = True
                    pages = ocr_pages
            else:
                # If specific pages are too short, OCR just those pages.
                short_pages = [
                    p for p in pages if len(p.text) < self.ocr_min_text_length
                ]
                if short_pages:
                    logger.info(
                        "OCR rescue on %d short pages in %s", len(short_pages), path
                    )
                    ocr_pages = ocr_pdf(path)
                    ocr_by_num = {p.page_num: p for p in ocr_pages}
                    rebuilt: List[PageText] = []
                    for p in pages:
                        if len(p.text) < self.ocr_min_text_length and p.page_num in ocr_by_num:
                            rebuilt.append(ocr_by_num[p.page_num])
                            used_ocr = True
                        else:
                            rebuilt.append(p)
                    pages = rebuilt

        return pages, used_ocr

    def _extract_pymupdf(self, path: Path) -> List[PageText]:
        try:
            import fitz  # PyMuPDF
        except ImportError:
            logger.warning("PyMuPDF not installed")
            return []
        out: List[PageText] = []
        try:
            with fitz.open(str(path)) as doc:
                for page_num, page in enumerate(doc, start=1):
                    text = page.get_text("text") or ""
                    if not text.strip():
                        # Try blocks for tricky layouts
                        blocks = page.get_text("blocks")
                        text = "\n".join(b[4] for b in blocks if b[4].strip())
                    text = text.strip()
                    if text:
                        out.append(
                            PageText(
                                page_num=page_num,
                                text=text,
                                char_count=len(text),
                                extracted_via="pymupdf",
                            )
                        )
        except Exception as e:
            logger.error("PyMuPDF failed on %s: %s", path, e)
            return []
        return out

    def _extract_pdfplumber(self, path: Path) -> List[PageText]:
        try:
            import pdfplumber
        except ImportError:
            logger.warning("pdfplumber not installed")
            return []
        out: List[PageText] = []
        try:
            with pdfplumber.open(str(path)) as pdf:
                for page_num, page in enumerate(pdf.pages, start=1):
                    text = (page.extract_text() or "").strip()
                    if text:
                        out.append(
                            PageText(
                                page_num=page_num,
                                text=text,
                                char_count=len(text),
                                extracted_via="pdfplumber",
                            )
                        )
        except Exception as e:
            logger.error("pdfplumber failed on %s: %s", path, e)
            return []
        return out

    # ----------------------------------------------------------------- DOCX

    def _extract_docx(self, path: Path) -> List[PageText]:
        """
        DOCX has no real page boundaries. We emit one synthetic page 1 with
        the full text. (Word repaginates dynamically based on render context,
        so any computed "page N" from python-docx would be misleading.)
        """
        try:
            import docx  # python-docx
        except ImportError:
            logger.error("python-docx not installed — cannot process %s", path)
            return []

        try:
            doc = docx.Document(str(path))
        except Exception as e:
            logger.error("Failed to open DOCX %s: %s", path, e)
            return []

        parts: List[str] = []
        for p in doc.paragraphs:
            if p.text and p.text.strip():
                parts.append(p.text.strip())
        # Pull text from tables too — contracts often put schedules in tables.
        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    if cell.text and cell.text.strip():
                        parts.append(cell.text.strip())

        text = "\n\n".join(parts).strip()
        if not text:
            return []
        return [
            PageText(
                page_num=1,
                text=text,
                char_count=len(text),
                extracted_via="docx",
            )
        ]
