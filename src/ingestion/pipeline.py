"""
Ingestion pipeline: file in → extracted pages → chunks → Document object.

This is the entry point called by the API when a user uploads a document.
The output Document is then handed to:
  - the analysis pipeline (for structured 12-field report), and
  - the vectorstore (for Ask-AI chat retrieval).
"""
from __future__ import annotations

import logging
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

from ..config import get_settings
from .chunker import LegalChunker
from .extractor import DocumentExtractor, ExtractionError, SUPPORTED_ALL
from .language import detect_language
from .models import Document

logger = logging.getLogger(__name__)


class IngestionPipeline:
    """Run extract → chunk → assemble Document end-to-end."""

    def __init__(self, settings=None):
        self.settings = settings or get_settings()
        self.extractor = DocumentExtractor(
            use_ocr_fallback=self.settings.ingestion.use_ocr_fallback,
            ocr_min_text_length=self.settings.ingestion.ocr_min_text_length,
        )
        self.chunker = LegalChunker(
            chunk_size=self.settings.rag.chunk_size,
            chunk_overlap=self.settings.rag.chunk_overlap,
        )

    def ingest(
        self,
        source_path: str | Path,
        original_filename: Optional[str] = None,
    ) -> Document:
        """
        Process a file. The source can be:
          - a file already in data/uploads/ (we still copy/rename to canonical name)
          - any external path (will be copied into data/uploads/)
        """
        src = Path(source_path)
        if not src.exists():
            raise ExtractionError(f"File not found: {src}")

        ext = src.suffix.lower()
        if ext not in SUPPORTED_ALL:
            raise ExtractionError(
                f"Unsupported file type: {ext}. "
                f"Supported: {sorted(SUPPORTED_ALL)}"
            )

        original = original_filename or src.name
        doc_id = uuid.uuid4().hex[:12]

        # Canonicalise: copy file into uploads dir under {doc_id}{ext}
        uploads_dir = self.settings.storage.uploads_dir
        uploads_dir.mkdir(parents=True, exist_ok=True)
        stored = uploads_dir / f"{doc_id}{ext}"
        if src.resolve() != stored.resolve():
            shutil.copy2(src, stored)
        else:
            stored = src

        logger.info("Ingesting %s → %s (doc_id=%s)", original, stored, doc_id)

        pages, used_ocr = self.extractor.extract(stored)
        if not pages:
            raise ExtractionError(
                f"Could not extract any text from {original}. "
                f"The file may be empty, corrupted, or a scanned image without "
                f"OCR available."
            )

        total_chars = sum(len(p.text) for p in pages)
        chunks = self.chunker.chunk(doc_id, pages)

        # Detect language from the first few pages of text — cheap, no LLM call.
        sample = "\n".join(p.text for p in pages[:3])
        language = detect_language(sample)
        logger.info("Detected language for %s: %s", doc_id, language)

        doc = Document(
            doc_id=doc_id,
            original_filename=original,
            stored_path=str(stored),
            file_ext=ext,
            file_size_bytes=stored.stat().st_size,
            total_pages=len(pages),
            total_chars=total_chars,
            pages=pages,
            chunks=chunks,
            ingested_at=datetime.utcnow(),
            used_ocr=used_ocr,
            language=language,
        )

        logger.info(
            "Ingested %s: %d pages, %d chars, %d chunks (ocr=%s, lang=%s)",
            doc_id, doc.total_pages, doc.total_chars, doc.num_chunks, used_ocr, language,
        )
        return doc
