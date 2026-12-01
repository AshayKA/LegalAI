"""
Citation validator.

The chat system prompt requires the LLM to cite pages as [p. N] (or [p. N, M]).
Once we have the final answer, this module:
  1. Extracts every [p. N] citation from the answer.
  2. Validates each cited page is among the pages of the retrieved chunks
     (i.e., the LLM actually had evidence for that page).
  3. Returns a Confidence verdict:
       "high"   - every citation validated
       "medium" - some citations validated, others unverifiable
       "low"    - answer has no citations at all on a factual question
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import List, Literal, Set

from ..core.vectorstore import SearchResult

logger = logging.getLogger(__name__)


Confidence = Literal["high", "medium", "low"]


_CITATION_RE = re.compile(r"\[\s*p\.?\s*(\d+(?:\s*[,;]\s*\d+)*)\s*\]", re.IGNORECASE)


@dataclass
class CitationCheck:
    confidence: Confidence
    cited_pages: List[int] = field(default_factory=list)
    valid_pages: List[int] = field(default_factory=list)
    invalid_pages: List[int] = field(default_factory=list)
    notes: str = ""


def _retrieved_pages(chunks: List[SearchResult]) -> Set[int]:
    pages: Set[int] = set()
    for c in chunks:
        p = c.metadata.get("page_num")
        if isinstance(p, int):
            pages.add(p)
        elif isinstance(p, str) and p.isdigit():
            pages.add(int(p))
    return pages


def validate_citations(
    answer: str, retrieved_chunks: List[SearchResult]
) -> CitationCheck:
    cited: List[int] = []
    for m in _CITATION_RE.finditer(answer):
        for part in re.split(r"[,;]", m.group(1)):
            part = part.strip()
            if part.isdigit():
                cited.append(int(part))

    cited_unique = sorted(set(cited))
    available = _retrieved_pages(retrieved_chunks)
    valid = [p for p in cited_unique if p in available]
    invalid = [p for p in cited_unique if p not in available]

    if not cited_unique:
        # No citations at all
        return CitationCheck(
            confidence="low",
            cited_pages=[],
            valid_pages=[],
            invalid_pages=[],
            notes="Answer contains no page citations.",
        )

    if invalid:
        return CitationCheck(
            confidence="medium",
            cited_pages=cited_unique,
            valid_pages=valid,
            invalid_pages=invalid,
            notes=(
                f"Cited page(s) {invalid} are not among the retrieved chunks "
                f"(pages: {sorted(available)})."
            ),
        )

    return CitationCheck(
        confidence="high",
        cited_pages=cited_unique,
        valid_pages=valid,
        invalid_pages=[],
        notes=f"All cited pages ({cited_unique}) match retrieved chunks.",
    )
