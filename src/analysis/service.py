"""
End-to-end document service.

Coordinates the full pipeline for a single uploaded file:
  1. Ingest (extract → chunk → Document)
  2. Index chunks in the vectorstore (embed → Chroma)
  3. Run the structured 12-field analysis
  4. Persist the analysis JSON to disk
  5. Update the SQLite history row

All errors are caught and reflected in the history row so the UI can
show a useful error state.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

from ..config import get_settings
from ..core.vectorstore import get_vectorstore
from ..ingestion.models import Document
from ..ingestion.pipeline import IngestionPipeline
from ..storage.history import get_history
from .analyzer import LegalAnalyzer
from .compare_schema import ContractComparison
from .comparator import ContractComparator
from .schema import LegalAnalysis
from .validate_schema import ChangeValidation
from .validator import ChangeValidator

logger = logging.getLogger(__name__)


class DocumentService:
    def __init__(self, settings=None):
        self.settings = settings or get_settings()
        self.pipeline = IngestionPipeline(self.settings)
        self.store = get_vectorstore()
        self.analyzer = LegalAnalyzer(settings=self.settings)
        self.comparator = ContractComparator(settings=self.settings)
        self.validator = ChangeValidator(settings=self.settings)
        self.history = get_history()

    # --------------------------------------------------------- public API

    def process_upload(
        self,
        file_path: str | Path,
        original_filename: str,
        matter_id: Optional[str] = None,
        job_id: Optional[str] = None,
    ) -> tuple[str, Optional[Document], Optional[LegalAnalysis], Optional[str]]:
        """
        Run the entire pipeline. Returns (doc_id, document, analysis, error_msg).
        On error, document/analysis may be None and error_msg is populated.

        Args:
            matter_id: which Matter the document belongs to. If None or unknown,
                       falls back to the "Inbox" sentinel matter.
            job_id:    if set, progress events are written to ProgressStore so
                       the UI can render a live status banner.
        """
        from ..storage.history import INBOX_MATTER_ID
        from .progress import get_progress
        progress = get_progress() if job_id else None

        def _stage(stage: str, **kw):
            if progress and job_id:
                progress.update(job_id, stage=stage, **kw)

        src = Path(file_path)
        ext = src.suffix.lower()
        size = src.stat().st_size if src.exists() else 0

        # Validate / default the matter
        if not matter_id or not self.history.get_matter(matter_id):
            matter_id = INBOX_MATTER_ID

        # Pre-register so the dashboard sees the upload immediately
        doc_id = ""
        try:
            _stage("extracting", detail="Reading file content…")
            # Run ingestion first to get the canonical doc_id
            doc = self.pipeline.ingest(src, original_filename=original_filename)
            doc_id = doc.doc_id
            self.history.add_document(
                doc_id=doc_id,
                original_filename=original_filename,
                file_ext=ext,
                file_size_bytes=size,
                status="analyzing",
                matter_id=matter_id,
            )
            _stage("chunking", doc_id=doc_id,
                   detail=f"{doc.total_pages} pages, {doc.num_chunks} sections, language={doc.language}")
            self.history.update_ingestion(
                doc_id=doc_id,
                total_pages=doc.total_pages,
                total_chars=doc.total_chars,
                used_ocr=doc.used_ocr,
                language=doc.language,
            )
        except Exception as e:
            logger.exception("Ingestion failed for %s", original_filename)
            if doc_id:
                self.history.mark_error(doc_id, str(e))
            _stage("error", error=str(e))
            return doc_id, None, None, str(e)

        # Index chunks for Ask-AI
        _stage("indexing", detail=f"Embedding {doc.num_chunks} sections…")
        try:
            self.store.index_chunks(doc_id, doc.chunks)
        except Exception as e:
            logger.exception("Vectorstore indexing failed for %s", doc_id)
            err = f"Indexing failed (chat may be unavailable): {e}"
            self.history.mark_error(doc_id, err)
            # Fall through to analysis attempt anyway

        # Look up the matter's type so the analyzer can pick the right profile
        matter_row = self.history.get_matter(matter_id)
        matter_type = matter_row.get("matter_type") if matter_row else None

        # Run structured analysis
        _stage("analyzing", detail=(
            "Asking the AI for a structured property report…"
            if matter_type == "property"
            else "Asking the AI for a structured report…"
        ))
        try:
            analysis = self.analyzer.analyze(doc, matter_type=matter_type)
        except Exception as e:
            logger.exception("Analysis failed for %s", doc_id)
            self.history.mark_error(doc_id, str(e))
            _stage("error", error=str(e))
            return doc_id, doc, None, str(e)

        # Persist analysis
        reports_dir = self.settings.storage.reports_dir
        reports_dir.mkdir(parents=True, exist_ok=True)
        analysis_path = reports_dir / f"{doc_id}.json"
        with analysis_path.open("w", encoding="utf-8") as f:
            json.dump(
                analysis.model_dump(mode="json"),
                f, ensure_ascii=False, indent=2, default=str,
            )

        self.history.update_analysis(
            doc_id=doc_id,
            analysis_json_path=str(analysis_path),
            document_type=analysis.document_type,
            risk_level=analysis.risk.level,
        )

        _stage(
            "done",
            doc_id=doc_id,
            document_type=analysis.document_type,
            risk_level=analysis.risk.level,
            detail="Report ready.",
        )
        logger.info(
            "process_upload complete: doc_id=%s pages=%d chunks=%d risk=%s",
            doc_id, doc.total_pages, doc.num_chunks, analysis.risk.level,
        )
        return doc_id, doc, analysis, None

    # ---------------------------------------------------------------- helpers

    def _report_path(self, doc_id: str, language: str) -> Path:
        """Canonical path for a per-language report JSON."""
        reports_dir = self.settings.storage.reports_dir
        reports_dir.mkdir(parents=True, exist_ok=True)
        if language and language != "en":
            return reports_dir / f"{doc_id}.{language}.json"
        return reports_dir / f"{doc_id}.json"

    def load_analysis(
        self, doc_id: str, language: str = "en"
    ) -> Optional[LegalAnalysis]:
        """
        Load the analysis for a doc, optionally in another supported language.

        For non-English languages: if a translated cache file exists, return it.
        Otherwise re-run the analyzer with the requested output language and
        cache the result on disk for the next request.
        """
        row = self.history.get(doc_id)
        if not row or not row.get("analysis_json_path"):
            return None

        path = self._report_path(doc_id, language)
        if path.exists():
            with path.open("r", encoding="utf-8") as f:
                return LegalAnalysis.model_validate(json.load(f))

        # English is the baseline; if the baseline file is missing something
        # has gone wrong upstream.
        if language == "en":
            base = Path(row["analysis_json_path"])
            if base.exists():
                with base.open("r", encoding="utf-8") as f:
                    return LegalAnalysis.model_validate(json.load(f))
            return None

        # Non-English request → translate (reusing the English analysis)
        return self._translate_report(doc_id, language)

    def _translate_report(self, doc_id: str, language: str) -> Optional[LegalAnalysis]:
        """
        Token-cheap path: localise the cached ENGLISH analysis instead of
        re-analysing the whole document. Falls back to a full re-analysis only
        if the cheap translation fails.
        """
        en = self.load_analysis(doc_id, "en")
        if en is not None:
            try:
                translated = self.analyzer.translate(en, language)
                path = self._report_path(doc_id, language)
                with path.open("w", encoding="utf-8") as f:
                    json.dump(
                        translated.model_dump(mode="json"),
                        f, ensure_ascii=False, indent=2, default=str,
                    )
                logger.info(
                    "Cached %s translation (reuse path) for doc %s at %s",
                    language, doc_id, path,
                )
                return translated
            except Exception as e:
                logger.warning(
                    "Reuse translation failed for %s in %s (%s); "
                    "falling back to full re-analysis", doc_id, language, e,
                )
        return self._translate_report_full(doc_id, language)

    def _translate_report_full(self, doc_id: str, language: str) -> Optional[LegalAnalysis]:
        """Fallback: re-run the analyzer on the original document text in `language`."""
        row = self.history.get(doc_id)
        if not row:
            return None
        # Re-ingest just enough to get the page text. We don't have the
        # Document object in memory anymore, so we extract again. This is
        # cheap — no embedding, no Chroma write.
        ext = row.get("file_ext", "")
        stored = self.settings.storage.uploads_dir / f"{doc_id}{ext}"
        if not stored.exists():
            logger.warning("Cannot translate %s — original file missing", doc_id)
            return None
        try:
            from ..ingestion.models import Document
            pages_raw, _ = self.pipeline.extractor.extract(stored)
            doc = Document(
                doc_id=doc_id,
                original_filename=row["original_filename"],
                stored_path=str(stored),
                file_ext=ext,
                total_pages=len(pages_raw),
                total_chars=sum(len(p.text) for p in pages_raw),
                pages=pages_raw,
                chunks=[],
                language=row.get("language") or "und",
            )
            # Preserve the matter_type so translated property reports keep
            # the property_details section.
            matter_type = row.get("matter_type")
            analysis = self.analyzer.analyze(
                doc, output_language=language, matter_type=matter_type,
            )
        except Exception as e:
            logger.exception("Translation re-analyze failed for %s in %s: %s",
                             doc_id, language, e)
            return None

        path = self._report_path(doc_id, language)
        with path.open("w", encoding="utf-8") as f:
            json.dump(
                analysis.model_dump(mode="json"),
                f, ensure_ascii=False, indent=2, default=str,
            )
        logger.info("Cached %s translation for doc %s at %s", language, doc_id, path)
        return analysis

    # ============================================================ COMPARE

    def _comparisons_dir(self) -> Path:
        d = self.settings.storage.data_dir / "comparisons"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _compare_cache_path(self, doc_a_id: str, doc_b_id: str) -> Path:
        # Order-preserving — (A,B) and (B,A) are distinct comparisons because
        # the LLM's "favors" judgment depends on which one is baseline.
        return self._comparisons_dir() / f"{doc_a_id}__{doc_b_id}.json"

    def _doc_from_history(self, doc_id: str) -> Optional[Document]:
        """Rebuild a lightweight Document from the stored upload."""
        row = self.history.get(doc_id)
        if not row:
            return None
        ext = row.get("file_ext", "")
        stored = self.settings.storage.uploads_dir / f"{doc_id}{ext}"
        if not stored.exists():
            logger.warning("Cannot rebuild doc %s — source missing", doc_id)
            return None
        try:
            pages, _ = self.pipeline.extractor.extract(stored)
        except Exception as e:
            logger.exception("Re-extract failed for %s: %s", doc_id, e)
            return None
        return Document(
            doc_id=doc_id,
            original_filename=row["original_filename"],
            stored_path=str(stored),
            file_ext=ext,
            total_pages=len(pages),
            total_chars=sum(len(p.text) for p in pages),
            pages=pages,
            chunks=[],
            language=row.get("language") or "und",
        )

    def compare(
        self, doc_a_id: str, doc_b_id: str, force: bool = False,
    ) -> tuple[Optional[ContractComparison], Optional[str]]:
        """
        Compare two ingested documents. Cached at data/comparisons/<a>__<b>.json.
        Returns (comparison, error_msg).
        """
        if doc_a_id == doc_b_id:
            return None, "Cannot compare a document with itself."

        cache = self._compare_cache_path(doc_a_id, doc_b_id)
        if cache.exists() and not force:
            try:
                with cache.open("r", encoding="utf-8") as f:
                    return ContractComparison.model_validate(json.load(f)), None
            except Exception as e:
                logger.warning("Stale cache for %s vs %s: %s", doc_a_id, doc_b_id, e)

        # Both documents must be ready and have an analysis on disk.
        a_row = self.history.get(doc_a_id)
        b_row = self.history.get(doc_b_id)
        if not a_row or not b_row:
            return None, "One or both documents not found."
        if a_row.get("status") != "ready" or b_row.get("status") != "ready":
            return None, "Both documents must be in 'ready' state before comparing."

        a_an = self.load_analysis(doc_a_id, language="en")
        b_an = self.load_analysis(doc_b_id, language="en")
        if not a_an or not b_an:
            return None, "Analysis JSON missing for one or both documents."

        a_doc = self._doc_from_history(doc_a_id)
        b_doc = self._doc_from_history(doc_b_id)
        if not a_doc or not b_doc:
            return None, "Original file missing on disk for one or both documents."

        try:
            cmp = self.comparator.compare(
                a_doc, b_doc,
                a_analysis=a_an.model_dump(mode="json"),
                b_analysis=b_an.model_dump(mode="json"),
            )
        except Exception as e:
            logger.exception("Comparator failed: %s", e)
            return None, str(e)

        with cache.open("w", encoding="utf-8") as f:
            json.dump(
                cmp.model_dump(mode="json"),
                f, ensure_ascii=False, indent=2, default=str,
            )
        logger.info("Cached comparison %s vs %s at %s", doc_a_id, doc_b_id, cache)
        return cmp, None

    def load_comparison(
        self, doc_a_id: str, doc_b_id: str,
    ) -> Optional[ContractComparison]:
        cache = self._compare_cache_path(doc_a_id, doc_b_id)
        if not cache.exists():
            return None
        try:
            with cache.open("r", encoding="utf-8") as f:
                return ContractComparison.model_validate(json.load(f))
        except Exception as e:
            logger.warning("load_comparison failed: %s", e)
            return None

    # ========================================================== VALIDATE
    # Change Validation (Contract Intelligence mode 2): verify that a revised
    # document implements a set of requested changes.

    def _validations_dir(self) -> Path:
        d = self.settings.storage.data_dir / "validations"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _validate_cache_path(self, a_id: str, b_id: str, notes: str) -> Path:
        import hashlib
        h = hashlib.md5((notes or "").encode("utf-8")).hexdigest()[:8]
        return self._validations_dir() / f"{a_id}__{b_id}__{h}.json"

    def validate_changes(
        self, doc_a_id: str, doc_b_id: str, change_notes: str = "",
        force: bool = False,
    ) -> tuple[Optional[ChangeValidation], Optional[str]]:
        """
        Verify whether revised doc B implements the changes requested over
        original doc A. Cached at data/validations/<a>__<b>__<noteshash>.json.
        Returns (validation, error_msg).
        """
        if doc_a_id == doc_b_id:
            return None, "Original and revised documents must be different."

        cache = self._validate_cache_path(doc_a_id, doc_b_id, change_notes)
        if cache.exists() and not force:
            try:
                with cache.open("r", encoding="utf-8") as f:
                    return ChangeValidation.model_validate(json.load(f)), None
            except Exception as e:
                logger.warning("Stale validation cache %s: %s", cache, e)

        a_row = self.history.get(doc_a_id)
        b_row = self.history.get(doc_b_id)
        if not a_row or not b_row:
            return None, "One or both documents not found."
        if a_row.get("status") != "ready" or b_row.get("status") != "ready":
            return None, "Both documents must finish processing before validation."

        a_doc = self._doc_from_history(doc_a_id)
        b_doc = self._doc_from_history(doc_b_id)
        if not a_doc or not b_doc:
            return None, "Original file missing on disk for one or both documents."

        try:
            result = self.validator.validate(a_doc, b_doc, change_notes=change_notes)
        except Exception as e:
            logger.exception("Validator failed: %s", e)
            return None, str(e)

        with cache.open("w", encoding="utf-8") as f:
            json.dump(
                result.model_dump(mode="json"),
                f, ensure_ascii=False, indent=2, default=str,
            )
        logger.info("Cached validation %s -> %s at %s", doc_a_id, doc_b_id, cache)
        return result, None

    # ============================================================= DELETE

    def delete(self, doc_id: str) -> None:
        # Try to delete vectorstore collection
        try:
            self.store.delete_doc(doc_id)
        except Exception as e:
            logger.warning("delete_doc vectorstore: %s", e)
        # Delete report file + any cached translations + uploaded source file
        row = self.history.get(doc_id)
        if row:
            p = row.get("analysis_json_path")
            if p and Path(p).exists():
                try:
                    Path(p).unlink()
                except Exception as e:
                    logger.warning("delete report file: %s", e)
            # Drop translated cache files matching <doc_id>.<lang>.json
            try:
                reports_dir = self.settings.storage.reports_dir
                for tp in reports_dir.glob(f"{doc_id}.*.json"):
                    tp.unlink(missing_ok=True)
            except Exception as e:
                logger.debug("translation cleanup: %s", e)
            # Drop the uploaded source file under data/uploads/
            try:
                ext = row.get("file_ext", "")
                src = self.settings.storage.uploads_dir / f"{doc_id}{ext}"
                src.unlink(missing_ok=True)
            except Exception as e:
                logger.debug("source file cleanup: %s", e)
            # Drop any cached comparisons this doc is part of
            try:
                cmp_dir = self.settings.storage.data_dir / "comparisons"
                if cmp_dir.exists():
                    for cp in cmp_dir.glob(f"{doc_id}__*.json"):
                        cp.unlink(missing_ok=True)
                    for cp in cmp_dir.glob(f"*__{doc_id}.json"):
                        cp.unlink(missing_ok=True)
            except Exception as e:
                logger.debug("comparison cleanup: %s", e)
        # Delete history row last
        self.history.delete(doc_id)
        logger.info("Deleted doc %s", doc_id)
