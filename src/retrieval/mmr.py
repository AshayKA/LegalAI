"""
Maximal Marginal Relevance (MMR) reranking for diversity.

Given a set of candidate chunks (with their embeddings) and a query embedding,
pick a top-k that balances:
  - relevance: similarity to the query
  - diversity: dissimilarity to already-picked chunks

Adapted from the patent project's vectorstore.py:search_chunks_mmr.

Falls back to plain top-k if any embeddings are missing (e.g., BM25-only hits).
"""
from __future__ import annotations

import logging
import math
from typing import List, Optional

from ..core.vectorstore import SearchResult

logger = logging.getLogger(__name__)


def _cosine(a: List[float], b: List[float]) -> float:
    if not a or not b:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def mmr_rerank(
    candidates: List[SearchResult],
    candidate_embeddings: List[List[float]],
    query_embedding: List[float],
    k: int = 8,
    lambda_mult: float = 0.5,
) -> List[SearchResult]:
    """
    Returns up to `k` candidates re-ranked for diversity.

    - lambda_mult=1.0  → pure relevance (collapses to top-k)
    - lambda_mult=0.0  → pure diversity (often degrades quality)
    - 0.4-0.6 is the typical sweet spot.
    """
    if not candidates:
        return []
    if len(candidates) <= k:
        return candidates

    # If any embedding missing or query embedding missing → fall back
    if not query_embedding or any(not e for e in candidate_embeddings):
        logger.debug("MMR fallback to top-k (missing embeddings)")
        return candidates[:k]

    n = len(candidates)
    selected_idx: List[int] = []
    remaining = list(range(n))

    while len(selected_idx) < k and remaining:
        best_pos = 0
        best_score = float("-inf")
        for pos, i in enumerate(remaining):
            relevance = _cosine(query_embedding, candidate_embeddings[i])
            if selected_idx:
                max_sim = max(
                    _cosine(candidate_embeddings[i], candidate_embeddings[j])
                    for j in selected_idx
                )
            else:
                max_sim = 0.0
            score = lambda_mult * relevance - (1.0 - lambda_mult) * max_sim
            if score > best_score:
                best_score = score
                best_pos = pos
        chosen = remaining.pop(best_pos)
        selected_idx.append(chosen)

    out = [candidates[i] for i in selected_idx]
    logger.info("MMR: selected %d from %d candidates (lambda=%.2f)", len(out), n, lambda_mult)
    return out
