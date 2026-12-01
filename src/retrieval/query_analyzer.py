"""
Lightweight query analyzer.

Classifies the user's question into a coarse intent + extracts a few useful
entities. Pure regex + heuristics — no LLM call. Output is consumed by:
  - the query expander (decides whether to paraphrase)
  - the hybrid retriever (intent can bias dense vs. sparse weighting)
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Literal


Intent = Literal[
    "date_lookup",      # "When does the lease expire?"
    "amount_lookup",    # "What's the rent?"
    "clause_lookup",    # "What does the termination clause say?"
    "yes_no",           # "Can I terminate early?"
    "party_lookup",     # "Who is the landlord?"
    "general",          # everything else
]


@dataclass
class QueryAnalysis:
    query: str
    intent: Intent = "general"
    is_question: bool = True
    entities: List[str] = field(default_factory=list)
    keywords: List[str] = field(default_factory=list)


_DATE_RE = re.compile(
    r"\b(when|date|expir|renew|terminat|notice period|deadline|due)\b",
    re.IGNORECASE,
)
_AMOUNT_RE = re.compile(
    r"\b(how much|cost|fee|rent|deposit|amount|price|salary|penalt|charge|tax|gst|usd|inr|eur|gbp|\$|₹|€)\b",
    re.IGNORECASE,
)
_CLAUSE_RE = re.compile(
    r"\b(clause|section|article|provision|paragraph|terms?|condition)\b",
    re.IGNORECASE,
)
_YESNO_RE = re.compile(
    r"^(can|may|am|is|are|do|does|will|should|could|would)\b",
    re.IGNORECASE,
)
_PARTY_RE = re.compile(
    r"\b(who is|landlord|tenant|employer|employee|party|parties|disclos|recipient|licensor|licensee|buyer|seller|vendor)\b",
    re.IGNORECASE,
)

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has",
    "have", "in", "is", "it", "of", "on", "or", "that", "the", "this", "to",
    "was", "were", "what", "when", "where", "which", "who", "why", "with",
    "i", "you", "we", "my", "our", "do", "does", "did", "can", "could", "may",
    "might", "would", "should",
}


def _keywords(query: str) -> List[str]:
    tokens = re.findall(r"[a-zA-Z][a-zA-Z\-]{2,}", query.lower())
    return [t for t in tokens if t not in _STOPWORDS]


def _entities(query: str) -> List[str]:
    """Very simple proper-noun-ish extractor — capitalised words mid-sentence."""
    words = query.split()
    out: List[str] = []
    for i, w in enumerate(words):
        cleaned = re.sub(r"[^A-Za-z]", "", w)
        if i > 0 and cleaned and cleaned[0].isupper() and len(cleaned) > 2:
            out.append(cleaned)
    return out


def analyze_query(query: str) -> QueryAnalysis:
    q = query.strip()
    intent: Intent = "general"
    if _DATE_RE.search(q):
        intent = "date_lookup"
    elif _AMOUNT_RE.search(q):
        intent = "amount_lookup"
    elif _PARTY_RE.search(q):
        intent = "party_lookup"
    elif _CLAUSE_RE.search(q):
        intent = "clause_lookup"
    elif _YESNO_RE.match(q):
        intent = "yes_no"

    is_q = q.endswith("?") or bool(_YESNO_RE.match(q))
    return QueryAnalysis(
        query=q,
        intent=intent,
        is_question=is_q,
        entities=_entities(q),
        keywords=_keywords(q),
    )
