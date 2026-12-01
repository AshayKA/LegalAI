"""
LLM-driven query expansion.

For a non-trivial query, generate 2-3 paraphrases that approach the same
intent from different angles. This improves recall for the dense retriever
because legal documents often use one phrasing and users another.

Cached in diskcache so the same query doesn't pay the LLM cost twice.
"""
from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import List, Optional

from ..config import get_settings
from ..core.llm import LLMClient, get_llm

logger = logging.getLogger(__name__)


EXPANSION_SYSTEM = """You are a query reformulation assistant for a legal-
document Q&A system. The user asked a question about a single document.
Your job is to produce 2-3 alternative phrasings that an information-retrieval
system would use to find relevant clauses in the document.

Rules:
- Each alternative must preserve the original intent.
- Each alternative should use DIFFERENT keywords/phrasings than the original.
  Prefer the legal/contract vocabulary the document likely uses.
  e.g. "Can I leave the apartment early?" → ["early termination clause",
        "notice period for tenant exit", "break clause"]
- Do not add information not in the original question.
- Return JSON only, this exact shape: {"queries": ["...", "...", "..."]}
- 2 alternatives is enough for very short questions; up to 3 for longer ones."""


class QueryExpander:
    def __init__(self, llm: Optional[LLMClient] = None, settings=None):
        self.settings = settings or get_settings()
        self.llm = llm or get_llm()
        self._cache = None
        try:
            import diskcache
            cache_dir = self.settings.storage.cache_dir / "query_expansion"
            cache_dir.mkdir(parents=True, exist_ok=True)
            self._cache = diskcache.Cache(directory=str(cache_dir), size_limit=50 * 1024 * 1024)
        except Exception as e:
            logger.warning("query_expansion cache unavailable: %s", e)
            self._cache = {}

    @staticmethod
    def _key(query: str) -> str:
        return hashlib.md5(query.strip().lower().encode("utf-8")).hexdigest()

    def expand(self, query: str) -> List[str]:
        """Return [original_query, paraphrase1, paraphrase2, ...]."""
        q = (query or "").strip()
        if not q:
            return []

        key = self._key(q)
        try:
            cached = (
                self._cache.get(key) if hasattr(self._cache, "get") else self._cache[key]
            )
        except KeyError:
            cached = None
        if cached:
            logger.debug("query_expansion cache hit for %r", q[:40])
            return [q] + cached

        try:
            response = self.llm.complete_json(
                messages=[
                    {"role": "system", "content": EXPANSION_SYSTEM},
                    {"role": "user", "content": f"Question: {q}"},
                ],
                max_tokens=256,
                temperature=0.3,
            )
            alts = response.get("queries", []) or []
            alts = [str(a).strip() for a in alts if str(a).strip() and str(a).strip() != q]
            alts = alts[:3]
            logger.info("query_expansion produced %d alternates for %r", len(alts), q[:40])
        except Exception as e:
            logger.warning("query_expansion failed (%s) — falling back to original only", e)
            alts = []

        try:
            if hasattr(self._cache, "set"):
                self._cache.set(key, alts, expire=30 * 86400)
            else:
                self._cache[key] = alts
        except Exception:
            pass

        return [q] + alts
