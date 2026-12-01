"""
Vector store for per-document chunk retrieval.

We keep ONE Chroma collection per uploaded document. This is intentional:
  - Retrieval for Ask-AI is always scoped to a single doc, so a per-doc
    collection means we never have to filter by doc_id at query time.
  - Deleting a document = delete one collection. No orphan chunks.
  - The two-stage patent-style retrieval is overkill here.

Collection name: "doc_<doc_id>" (Chroma names must match ^[a-zA-Z0-9_-]{3,63}$).
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import chromadb
from chromadb.config import Settings as ChromaSettings

from ..config import get_settings
from ..ingestion.models import Chunk
from .embeddings import EmbeddingsService, get_embeddings

logger = logging.getLogger(__name__)


@dataclass
class SearchResult:
    """One retrieved chunk + its score."""
    chunk_id: str
    text: str
    metadata: Dict[str, Any]
    score: float  # higher is better (similarity ∈ [0, 1])
    embedding: Optional[List[float]] = None


def _safe_collection_name(doc_id: str) -> str:
    # Chroma collection names: 3-63 chars, alnum + _ + -
    cleaned = re.sub(r"[^a-zA-Z0-9_-]", "", doc_id)
    name = f"doc_{cleaned}"
    return name[:63]


class VectorStore:
    """Per-document Chroma vectorstore."""

    def __init__(self, settings=None, embeddings: Optional[EmbeddingsService] = None):
        self.settings = settings or get_settings()
        self.embeddings = embeddings or get_embeddings()
        self._client: Optional[chromadb.PersistentClient] = None

    def _get_client(self) -> chromadb.PersistentClient:
        if self._client is None:
            persist = Path(self.settings.storage.vectorstore_dir)
            persist.mkdir(parents=True, exist_ok=True)
            self._client = chromadb.PersistentClient(
                path=str(persist),
                settings=ChromaSettings(anonymized_telemetry=False),
            )
            logger.info("Chroma client initialised at %s", persist)
        return self._client

    def _collection(self, doc_id: str):
        client = self._get_client()
        name = _safe_collection_name(doc_id)
        return client.get_or_create_collection(
            name=name, metadata={"doc_id": doc_id}
        )

    # ----------------------------------------------------------------- write

    def index_chunks(self, doc_id: str, chunks: List[Chunk]) -> int:
        """Embed and upsert all chunks for one document. Returns chunks indexed."""
        if not chunks:
            return 0
        col = self._collection(doc_id)
        texts = [c.text for c in chunks]
        t0 = time.time()
        vectors = self.embeddings.embed_batch(texts)
        logger.info(
            "index_chunks: embedded %d chunks for %s in %.0fms",
            len(chunks), doc_id, (time.time() - t0) * 1000,
        )

        col.upsert(
            ids=[c.chunk_id for c in chunks],
            documents=texts,
            metadatas=[c.to_chroma_metadata() for c in chunks],
            embeddings=vectors,
        )
        logger.info("index_chunks: %d chunks upserted into %s", len(chunks), col.name)
        return len(chunks)

    def delete_doc(self, doc_id: str) -> bool:
        client = self._get_client()
        name = _safe_collection_name(doc_id)
        try:
            client.delete_collection(name)
            logger.info("Deleted collection %s", name)
            return True
        except Exception as e:
            logger.warning("delete_collection %s failed: %s", name, e)
            return False

    # ----------------------------------------------------------------- read

    def search(
        self,
        doc_id: str,
        query: str,
        k: int = 20,
        with_embeddings: bool = False,
    ) -> Tuple[List[SearchResult], Optional[List[float]]]:
        """
        Dense semantic search within one document's collection.

        Returns:
            (results, query_embedding) — query_embedding only returned when
            with_embeddings=True (saves a re-embed for downstream MMR).
        """
        col = self._collection(doc_id)
        q_vec = self.embeddings.embed_text(query)
        t0 = time.time()
        include = ["documents", "metadatas", "distances"]
        if with_embeddings:
            include.append("embeddings")
        raw = col.query(
            query_embeddings=[q_vec], n_results=k, include=include
        )
        logger.debug(
            "vector search: doc=%s k=%d in %.0fms", doc_id, k, (time.time() - t0) * 1000
        )

        out: List[SearchResult] = []
        if not raw or not raw.get("ids") or not raw["ids"][0]:
            return out, (q_vec if with_embeddings else None)

        ids = raw["ids"][0]
        docs = raw.get("documents", [[]])[0]
        mds = raw.get("metadatas", [[]])[0]
        dists = raw.get("distances", [[]])[0]
        embs = (raw.get("embeddings") or [[]])[0] if with_embeddings else [None] * len(ids)

        for i, cid in enumerate(ids):
            distance = dists[i] if i < len(dists) else 0.0
            # Chroma default is L2; convert to similarity-ish score in [0, 1]
            score = 1.0 / (1.0 + distance) if distance is not None else 0.0
            emb = embs[i] if (with_embeddings and i < len(embs)) else None
            if emb is not None and hasattr(emb, "tolist"):
                emb = emb.tolist()
            out.append(
                SearchResult(
                    chunk_id=cid,
                    text=docs[i] if i < len(docs) else "",
                    metadata=mds[i] if i < len(mds) else {},
                    score=score,
                    embedding=emb,
                )
            )
        return out, (q_vec if with_embeddings else None)

    def get_all_chunks(self, doc_id: str) -> List[SearchResult]:
        """Return every chunk for a doc (for BM25 indexing in hybrid search)."""
        col = self._collection(doc_id)
        raw = col.get(include=["documents", "metadatas"])
        out: List[SearchResult] = []
        if not raw or not raw.get("ids"):
            return out
        for i, cid in enumerate(raw["ids"]):
            out.append(
                SearchResult(
                    chunk_id=cid,
                    text=raw["documents"][i] if i < len(raw["documents"]) else "",
                    metadata=raw["metadatas"][i] if i < len(raw["metadatas"]) else {},
                    score=0.0,
                )
            )
        return out

    def count(self, doc_id: str) -> int:
        return self._collection(doc_id).count()


_singleton: Optional[VectorStore] = None


def get_vectorstore() -> VectorStore:
    global _singleton
    if _singleton is None:
        _singleton = VectorStore()
    return _singleton
