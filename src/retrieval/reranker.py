"""
Optional cross-encoder reranker.

Loaded lazily ONLY when the user enables "Deep search" (RAG_USE_RERANKER=true
or per-request override). First load downloads the model (~80 MB) and pins
it in CPU memory; subsequent calls are ~30 ms per chunk.

If sentence-transformers isn't installed, this is a no-op.
"""
from __future__ import annotations

import logging
from typing import List, Optional

from ..config import get_settings
from ..core.vectorstore import SearchResult

logger = logging.getLogger(__name__)


_MODEL = None
_MODEL_NAME: Optional[str] = None


def _load_model(name: str):
    global _MODEL, _MODEL_NAME
    if _MODEL is not None and _MODEL_NAME == name:
        return _MODEL
    try:
        from sentence_transformers import CrossEncoder
    except ImportError:
        logger.warning(
            "sentence-transformers not installed — cross-encoder rerank skipped"
        )
        return None
    logger.info("Loading cross-encoder model %r (first call may download)", name)
    _MODEL = CrossEncoder(name)
    _MODEL_NAME = name
    return _MODEL


def rerank(
    query: str,
    candidates: List[SearchResult],
    top_k: int = 8,
    model_name: Optional[str] = None,
) -> List[SearchResult]:
    if not candidates:
        return []
    settings = get_settings()
    model_name = model_name or settings.rag.reranker_model
    model = _load_model(model_name)
    if model is None:
        return candidates[:top_k]

    pairs = [(query, c.text) for c in candidates]
    try:
        scores = model.predict(pairs).tolist()  # type: ignore[attr-defined]
    except Exception as e:
        logger.warning("CrossEncoder.predict failed (%s) — returning original order", e)
        return candidates[:top_k]

    order = sorted(range(len(candidates)), key=lambda i: scores[i], reverse=True)
    out: List[SearchResult] = []
    for pos in order[:top_k]:
        c = candidates[pos]
        c.score = float(scores[pos])
        out.append(c)
    logger.info("Cross-encoder rerank: kept %d of %d", len(out), len(candidates))
    return out
