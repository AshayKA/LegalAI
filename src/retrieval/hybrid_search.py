"""
Hybrid retrieval: dense (Chroma) + sparse (BM25) merged via Reciprocal Rank Fusion.

For one document and one (or several expanded) query strings:
  1. Dense: embed each query and Chroma-search the doc's collection. Take top-K.
  2. Sparse: build/cache a BM25 index over all chunks of the doc. Score each
     query string. Take top-K.
  3. Fuse: Reciprocal Rank Fusion across all rankings produces a final ordering.

BM25 indices are cached in-memory per doc_id (cheap to rebuild — tokenisation
over a few hundred chunks is fast). They live for the process lifetime.
"""
from __future__ import annotations

import logging
import re
from collections import defaultdict
from typing import Dict, List, Optional, Tuple

from ..core.vectorstore import SearchResult, VectorStore, get_vectorstore

logger = logging.getLogger(__name__)


# Module-level cache: doc_id → (chunk_ids, tokenised_corpus, BM25Okapi instance)
_BM25_CACHE: Dict[str, Tuple[List[str], List[List[str]], object, List[SearchResult]]] = {}


_TOKEN_RE = re.compile(r"[a-zA-Z][a-zA-Z\-]{1,}|\d+")


def _tokenize(text: str) -> List[str]:
    return [t.lower() for t in _TOKEN_RE.findall(text or "")]


def _bm25_for(doc_id: str, store: VectorStore):
    """Build (or reuse cached) BM25 index for one document."""
    cached = _BM25_CACHE.get(doc_id)
    if cached:
        return cached

    try:
        from rank_bm25 import BM25Okapi
    except ImportError:
        logger.warning("rank-bm25 not installed — falling back to dense-only retrieval")
        return None

    chunks = store.get_all_chunks(doc_id)
    if not chunks:
        return None

    corpus = [_tokenize(c.text) for c in chunks]
    bm25 = BM25Okapi(corpus)
    ids = [c.chunk_id for c in chunks]
    cached = (ids, corpus, bm25, chunks)
    _BM25_CACHE[doc_id] = cached
    logger.info("BM25 index built for %s (%d chunks)", doc_id, len(chunks))
    return cached


def _rrf_merge(
    rankings: List[List[str]],
    k: int = 60,
) -> List[Tuple[str, float]]:
    """
    Reciprocal Rank Fusion. For each chunk_id, score is sum over rankings of
    1 / (k + rank). Higher score = better. k=60 is the standard RRF constant.

    Returns list of (chunk_id, score) sorted descending.
    """
    scores: Dict[str, float] = defaultdict(float)
    for ranking in rankings:
        for rank, chunk_id in enumerate(ranking, start=1):
            scores[chunk_id] += 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda x: x[1], reverse=True)


def invalidate_bm25_cache(doc_id: Optional[str] = None) -> None:
    if doc_id is None:
        _BM25_CACHE.clear()
    else:
        _BM25_CACHE.pop(doc_id, None)


def hybrid_search(
    doc_id: str,
    queries: List[str],
    dense_k: int = 20,
    sparse_k: int = 20,
    final_k: int = 20,
    store: Optional[VectorStore] = None,
) -> Tuple[List[SearchResult], List[float], List[List[float]]]:
    """
    Run dense + sparse retrieval over each query in `queries` (first is the
    original; rest are paraphrases), merge with RRF, return top final_k results.

    Returns:
        (results, query_embedding_for_original, candidate_embeddings)
        — candidate_embeddings parallels `results`, populated from Chroma so
        the downstream MMR doesn't need to re-embed.
    """
    if not queries:
        return [], [], []

    store = store or get_vectorstore()

    # --- Dense rankings (one per query) -----------------------------------
    dense_rankings: List[List[str]] = []
    chunk_meta: Dict[str, SearchResult] = {}
    primary_q_embedding: List[float] = []

    for i, q in enumerate(queries):
        with_emb = (i == 0)  # only need embeddings on the primary query
        results, q_emb = store.search(doc_id, q, k=dense_k, with_embeddings=with_emb)
        if i == 0 and q_emb is not None:
            primary_q_embedding = q_emb
        dense_rankings.append([r.chunk_id for r in results])
        for r in results:
            # Store the first time we see each chunk; preserve embedding if returned.
            existing = chunk_meta.get(r.chunk_id)
            if existing is None or (r.embedding and not existing.embedding):
                chunk_meta[r.chunk_id] = r

    # --- Sparse rankings (BM25) -------------------------------------------
    sparse_rankings: List[List[str]] = []
    bm25_pack = _bm25_for(doc_id, store)
    if bm25_pack:
        ids, _, bm25, all_chunks = bm25_pack
        # Make sure chunk_meta has every BM25-hit chunk so we can return SearchResult
        for c in all_chunks:
            chunk_meta.setdefault(c.chunk_id, c)
        for q in queries:
            toks = _tokenize(q)
            if not toks:
                continue
            scores = bm25.get_scores(toks)
            ranked_idx = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)
            sparse_rankings.append([ids[i] for i in ranked_idx[:sparse_k]])

    # --- RRF merge --------------------------------------------------------
    all_rankings = dense_rankings + sparse_rankings
    fused = _rrf_merge(all_rankings)

    # --- Materialise top-K SearchResults ---------------------------------
    top_ids = [cid for cid, _ in fused[:final_k]]
    final_results: List[SearchResult] = []
    final_embeddings: List[List[float]] = []
    for cid in top_ids:
        sr = chunk_meta.get(cid)
        if sr is None:
            continue
        # If dense path didn't yield an embedding, leave as None.
        # MMR will gracefully degrade if embeddings missing.
        sr.score = next((s for c, s in fused if c == cid), 0.0)
        final_results.append(sr)
        final_embeddings.append(sr.embedding or [])

    logger.info(
        "hybrid_search: doc=%s queries=%d dense_rankings=%d sparse_rankings=%d "
        "→ %d fused results",
        doc_id, len(queries), len(dense_rankings), len(sparse_rankings),
        len(final_results),
    )
    return final_results, primary_q_embedding, final_embeddings
