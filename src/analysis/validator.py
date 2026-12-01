"""
Change validator (Contract Intelligence — mode 2).

Takes an original (A) and revised (B) document plus optional change-request
notes, and produces a structured ChangeValidation via one JSON-mode LLM call.
Mirrors the ContractComparator design.
"""
from __future__ import annotations

import logging
from typing import Optional

from ..core.llm import LLMClient, get_llm
from ..ingestion.models import Document
from .analyzer import build_paged_text
from .validate_prompts import VALIDATION_SYSTEM, build_validate_user_message
from .validate_schema import ChangeValidation

logger = logging.getLogger(__name__)

_PER_SIDE_CHARS = 55_000


class ChangeValidator:
    def __init__(self, llm: Optional[LLMClient] = None, settings=None):
        from ..config import get_settings
        self.settings = settings or get_settings()
        self.llm = llm or get_llm()

    def validate(
        self,
        doc_a: Document,
        doc_b: Document,
        change_notes: str = "",
    ) -> ChangeValidation:
        a_paged, a_trunc = build_paged_text(doc_a, max_chars=_PER_SIDE_CHARS)
        b_paged, b_trunc = build_paged_text(doc_b, max_chars=_PER_SIDE_CHARS)

        messages = [
            {"role": "system", "content": VALIDATION_SYSTEM},
            {
                "role": "user",
                "content": build_validate_user_message(a_paged, b_paged, change_notes),
            },
        ]

        logger.info(
            "Validating changes %s -> %s (notes=%s)",
            doc_a.doc_id, doc_b.doc_id, bool((change_notes or "").strip()),
        )

        raw = self.llm.complete_json(
            messages,
            max_tokens=self.settings.llm.max_tokens,
            temperature=self.settings.llm.analysis_temperature,
        )

        raw.setdefault("doc_a_id", doc_a.doc_id)
        raw.setdefault("doc_b_id", doc_b.doc_id)
        raw.setdefault("a_filename", doc_a.original_filename)
        raw.setdefault("b_filename", doc_b.original_filename)
        raw["had_notes"] = bool((change_notes or "").strip())

        try:
            result = ChangeValidation.model_validate(raw)
        except Exception as e:
            logger.error("ChangeValidation schema validation failed: %s", e)
            result = ChangeValidation.model_validate({
                k: v for k, v in raw.items()
                if k in ChangeValidation.model_fields
            })

        result.model = self.settings.llm.azure_deployment
        usage = self.llm.get_stats().get("last_usage")
        if usage:
            result.tokens_used = usage["total_tokens"]
        if a_trunc or b_trunc:
            result.notes = (
                "One or both documents were truncated; changes on later pages "
                "may not be fully reflected."
            )

        logger.info(
            "Validation complete: %d requested, %d unrequested",
            len(result.requested_changes), len(result.unrequested_changes),
        )
        return result
