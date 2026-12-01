"""
OCR fallback for scanned PDFs and image uploads.

Uses pytesseract + Pillow + PyMuPDF (to rasterize PDF pages). If Tesseract
is not installed on the system, OCR is silently skipped and an empty list
is returned - the rest of the pipeline tolerates this and the user is shown
a friendly error in the UI.
"""
from __future__ import annotations

import io
import logging
import shutil
from pathlib import Path
from typing import List

from .models import PageText

logger = logging.getLogger(__name__)


def _tesseract_available() -> bool:
    """Check if the tesseract binary is on PATH."""
    return shutil.which("tesseract") is not None


def _vision_ocr_pdf(pdf_path: Path, dpi: int = 200, max_pages: int = 30) -> List[PageText]:
    """OCR a PDF by rasterizing pages and reading them with the vision model."""
    try:
        import fitz  # PyMuPDF
        from ..core.vision import ocr_image_bytes
    except ImportError as e:
        logger.warning("Vision OCR unavailable (%s) for %s", e, pdf_path)
        return []
    pages: List[PageText] = []
    try:
        with fitz.open(str(pdf_path)) as doc:
            mat = fitz.Matrix(dpi / 72, dpi / 72)
            for page_num, page in enumerate(doc, start=1):
                if page_num > max_pages:
                    break
                try:
                    pix = page.get_pixmap(matrix=mat, alpha=False)
                    text, ok = ocr_image_bytes(pix.tobytes("png"), "image/png")
                    if ok and text:
                        pages.append(PageText(page_num=page_num, text=text,
                                              char_count=len(text), extracted_via="ocr"))
                except Exception as e:
                    logger.warning("Vision OCR failed on %s page %d: %s", pdf_path, page_num, e)
    except Exception as e:
        logger.error("Vision OCR pipeline failed for %s: %s", pdf_path, e)
        return []
    logger.info("Vision OCR read %d page(s) of %s", len(pages), pdf_path)
    return pages


def ocr_pdf(pdf_path: Path, dpi: int = 200) -> List[PageText]:
    """
    OCR every page of a PDF. Uses the vision model first (far better on photos,
    handwriting and Indic scripts), falling back to Tesseract when available.
    """
    pages = _vision_ocr_pdf(pdf_path, dpi=dpi)
    if pages:
        return pages

    if not _tesseract_available():
        logger.warning("Tesseract not on PATH — OCR fallback skipped for %s", pdf_path)
        return []

    try:
        import fitz  # PyMuPDF
        import pytesseract
        from PIL import Image
    except ImportError as e:
        logger.warning("OCR dependency missing (%s) — skipping OCR for %s", e, pdf_path)
        return []

    pages: List[PageText] = []
    try:
        with fitz.open(str(pdf_path)) as doc:
            zoom = dpi / 72
            mat = fitz.Matrix(zoom, zoom)
            for page_num, page in enumerate(doc, start=1):
                try:
                    pix = page.get_pixmap(matrix=mat, alpha=False)
                    img = Image.open(io.BytesIO(pix.tobytes("png")))
                    text = pytesseract.image_to_string(img).strip()
                    if text:
                        pages.append(
                            PageText(
                                page_num=page_num,
                                text=text,
                                char_count=len(text),
                                extracted_via="ocr",
                            )
                        )
                except Exception as e:
                    logger.warning("OCR failed on %s page %d: %s", pdf_path, page_num, e)
    except Exception as e:
        logger.error("OCR pipeline failed for %s: %s", pdf_path, e)
        return []

    logger.info("OCR extracted text from %d/%d pages of %s", len(pages), len(pages), pdf_path)
    return pages


def ocr_image(image_path: Path) -> List[PageText]:
    """
    OCR a single image file (jpg, png, photo of a document…) as 'page 1'.
    Uses the vision model first, falling back to Tesseract when available.
    """
    try:
        from ..core.vision import ocr_image_file
        text, ok = ocr_image_file(image_path)
        if ok and text:
            logger.info("Vision OCR read %d chars from %s", len(text), image_path)
            return [PageText(page_num=1, text=text, char_count=len(text),
                             extracted_via="ocr")]
        logger.warning("Vision OCR found no usable text in %s", image_path)
    except Exception as e:
        logger.warning("Vision OCR failed for %s (%s) — trying Tesseract", image_path, e)

    if not _tesseract_available():
        logger.warning("Tesseract not on PATH — OCR skipped for image %s", image_path)
        return []

    try:
        import pytesseract
        from PIL import Image
    except ImportError as e:
        logger.warning("OCR deps missing (%s) — skipping image %s", e, image_path)
        return []

    try:
        img = Image.open(image_path)
        text = pytesseract.image_to_string(img).strip()
        if not text:
            return []
        return [
            PageText(
                page_num=1,
                text=text,
                char_count=len(text),
                extracted_via="ocr",
            )
        ]
    except Exception as e:
        logger.error("OCR failed on image %s: %s", image_path, e)
        return []
