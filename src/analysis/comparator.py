"""
Contract comparator.

Takes two pre-analyzed documents (A, B) and produces a structured
ContractComparison via one JSON-mode LLM call.

Texts are aggressively budgeted: each side gets up to half the input
budget. For very long docs we still rely on the structured analysis +
truncated full text.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from ..core.llm import LLMClient, get_llm
from ..ingestion.models import Document
from .analyzer import build_paged_text
from .compare_prompts import COMPARISON_SYSTEM, build_compare_user_message
from .compare_schema import ContractComparison

logger = logging.getLogger(__name__)


# Half of the analyzer budget — leaves room for both texts plus structured
# analyses plus the JSON response.
_PER_SIDE_CHARS = 55_000


class ContractComparator:
    def __init__(self, llm: Optional[LLMClient] = None, settings=None):
        from ..config import get_settings
        self.settings = settings or get_settings()
        self.llm = llm or get_llm()

    def compare(
        self,
        doc_a: Document,
        doc_b: Document,
        a_analysis: Dict[str, Any],
        b_analysis: Dict[str, Any],
    ) -> ContractComparison:
        a_paged, a_trunc = build_paged_text(doc_a, max_chars=_PER_SIDE_CHARS)
        b_paged, b_trunc = build_paged_text(doc_b, max_chars=_PER_SIDE_CHARS)

        messages = [
            {"role": "system", "content": COMPARISON_SYSTEM},
            {
                "role": "user",
                "content": build_compare_user_message(
                    a_paged, b_paged, a_analysis, b_analysis,
                ),
            },
        ]

        logger.info(
            "Comparing %s vs %s (a=%d chars trunc=%s, b=%d chars trunc=%s)",
            doc_a.doc_id, doc_b.doc_id,
            len(a_paged), a_trunc, len(b_paged), b_trunc,
        )

        raw = self.llm.complete_json(
            messages,
            max_tokens=self.settings.llm.max_tokens,
            temperature=self.settings.llm.analysis_temperature,
        )

        # Stamp metadata fields the LLM doesn't fill
        raw.setdefault("doc_a_id", doc_a.doc_id)
        raw.setdefault("doc_b_id", doc_b.doc_id)
        raw.setdefault("a_filename", doc_a.original_filename)
        raw.setdefault("b_filename", doc_b.original_filename)
        raw.setdefault("a_doc_type", a_analysis.get("document_type", ""))
        raw.setdefault("b_doc_type", b_analysis.get("document_type", ""))

        try:
            cmp = ContractComparison.model_validate(raw)
        except Exception as e:
            logger.error("Comparison schema validation failed: %s", e)
            cmp = ContractComparison.model_validate({
                k: v for k, v in raw.items()
                if k in ContractComparison.model_fields
            })

        cmp.model = self.settings.llm.azure_deployment
        usage = self.llm.get_stats().get("last_usage")
        if usage:
            cmp.tokens_used = usage["total_tokens"]
        if a_trunc or b_trunc:
            cmp.notes = (
                "One or both documents were truncated for comparison. "
                "Material changes on later pages may not be reflected."
            )

        logger.info(
            "Comparison complete: %d added, %d removed, %d modified, risk %s→%s",
            len(cmp.added), len(cmp.removed), len(cmp.modified),
            cmp.risk_delta.a_level, cmp.risk_delta.b_level,
        )
        return cmp
