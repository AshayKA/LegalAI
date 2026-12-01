"""
Document analyzer — runs the 12-field structured analysis.

Takes a Document (from src.ingestion), builds a paged text view, sends it
to the LLM with the ANALYSIS_SYSTEM prompt + json response format, parses the
result into a LegalAnalysis Pydantic model.

If the document is very long, the text is truncated to a safe budget
(~28k tokens of context room, leaving headroom for the response). For a
production map-reduce fallback we can add a second-pass summariser later.
"""
from __future__ import annotations

import logging
from typing import Optional

from ..core.llm import LLMClient, get_llm
from ..ingestion.models import Document
from .prompts import (
    ANALYSIS_SYSTEM, PROPERTY_PROFILE_ADDENDUM, TRANSLATE_SYSTEM,
    build_analysis_user_message, build_translate_user_message,
)
from .schema import LegalAnalysis

logger = logging.getLogger(__name__)


# Rough char→token ratio for English: ~4 chars/token. We budget conservatively.
MAX_INPUT_CHARS = 110_000  # ≈ 27.5k tokens, leaves ~5k for the JSON response


def build_paged_text(doc: Document, max_chars: int = MAX_INPUT_CHARS) -> tuple[str, bool]:
    """
    Render the document with explicit page markers so the LLM can cite them.

    Returns (text, was_truncated).
    """
    parts: list[str] = []
    total = 0
    truncated = False
    for page in doc.pages:
        header = f"\n---- PAGE {page.page_num} ----\n"
        chunk = header + page.text
        if total + len(chunk) > max_chars:
            remaining = max_chars - total
            if remaining > 200:
                parts.append(chunk[:remaining])
            truncated = True
            break
        parts.append(chunk)
        total += len(chunk)
    return "".join(parts).strip(), truncated


class LegalAnalyzer:
    """Run the 12-field structured analysis on one document."""

    def __init__(self, llm: Optional[LLMClient] = None, settings=None):
        from ..config import get_settings
        self.settings = settings or get_settings()
        self.llm = llm or get_llm()

    def analyze(
        self,
        doc: Document,
        output_language: str = "en",
        matter_type: Optional[str] = None,
    ) -> LegalAnalysis:
        """
        Run the 12-field structured analysis on a document.

        Args:
            output_language: ISO 639-1 code for the prose-field language.
                             "en", "hi", or "kn". Defaults to English.
            matter_type:     'contract' | 'property' | 'other' | None.
                             When 'property', the analyzer extends its schema
                             with property-specific fields and red flags.
        """
        paged, truncated = build_paged_text(doc)
        logger.info(
            "Analyzing %s: %d pages, %d chars (truncated=%s, output_lang=%s, matter_type=%s)",
            doc.doc_id, doc.total_pages, len(paged), truncated, output_language,
            matter_type,
        )

        system_prompt = ANALYSIS_SYSTEM
        if matter_type == "property":
            system_prompt = ANALYSIS_SYSTEM + "\n\n" + PROPERTY_PROFILE_ADDENDUM

        messages = [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": build_analysis_user_message(paged, output_language),
            },
        ]

        raw = self.llm.complete_json(
            messages,
            max_tokens=self.settings.llm.max_tokens,
            temperature=self.settings.llm.analysis_temperature,
        )

        try:
            analysis = LegalAnalysis.model_validate(raw)
        except Exception as e:
            logger.error("LegalAnalysis schema validation failed: %s", e)
            # Best effort: drop unknown fields, fill defaults
            analysis = LegalAnalysis.model_validate(
                {k: v for k, v in raw.items() if k in LegalAnalysis.model_fields}
            )

        analysis.model = self.settings.llm.azure_deployment
        if self.llm.get_stats().get("last_usage"):
            analysis.tokens_used = self.llm.get_stats()["last_usage"]["total_tokens"]
        if truncated:
            analysis.notes = (
                f"Document was longer than the analyser's input budget "
                f"({MAX_INPUT_CHARS:,} chars). Analysis is based on the first "
                f"~{MAX_INPUT_CHARS//1000}k characters only."
            )

        logger.info(
            "Analysis complete: type=%r risk=%s flags=%d tokens=%s",
            analysis.document_type, analysis.risk.level,
            len(analysis.red_flags), analysis.tokens_used,
        )
        return analysis

    def translate(self, analysis: LegalAnalysis, output_language: str) -> LegalAnalysis:
        """
        Token-cheap localisation: translate the prose fields of an already
        computed English analysis instead of re-analysing the whole document.

        Reuses work we already paid for — input is the small analysis object,
        not the full document text. Names/dates/amounts/citations stay verbatim.
        """
        import json as _json

        src = analysis.model_dump(mode="json")
        # Don't spend tokens translating bookkeeping fields.
        for k in ("model", "tokens_used", "notes"):
            src.pop(k, None)

        messages = [
            {"role": "system", "content": TRANSLATE_SYSTEM},
            {
                "role": "user",
                "content": build_translate_user_message(
                    _json.dumps(src, ensure_ascii=False), output_language
                ),
            },
        ]
        raw = self.llm.complete_json(
            messages,
            max_tokens=self.settings.llm.max_tokens,
            temperature=0.0,
        )
        try:
            out = LegalAnalysis.model_validate(raw)
        except Exception as e:
            logger.error("Translation schema validation failed: %s", e)
            out = LegalAnalysis.model_validate(
                {k: v for k, v in raw.items() if k in LegalAnalysis.model_fields}
            )
        out.model = analysis.model
        logger.info("Translated analysis for doc to %s (reuse path)", output_language)
        return out
