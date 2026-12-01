"""
Ask-AI chat orchestrator.

Pipeline (see project README/RAG section):

    User question
        ↓
    [1] Query Analyzer        — classify intent, extract keywords
        ↓
    [2] Query Expansion       — LLM paraphrase (cached) when enabled
        ↓
    [3] Hybrid Retrieval      — Dense (Chroma) + Sparse (BM25) → RRF fusion
        ↓
    [4] MMR Diversity         — top-N candidates → top-K diverse
        ↓
    [5] Cross-Encoder Rerank  — optional "Deep search" mode
        ↓
    [6] Context Assembly      — chunks → [Page N | Section: ...] block
        ↓
    [7] Streaming LLM         — sync `answer()` or async `stream_answer()`
        ↓
    [8] Citation Validator    — post-process [p. N] citation check

Two call surfaces:
  - answer(doc_id, question)         → ChatResult dict with answer + diagnostics
  - stream_answer(doc_id, question)  → async generator yielding SSE-style dicts
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Dict, List, Optional

from ..analysis.prompts import CHAT_SYSTEM, build_chat_user_message
from ..config import get_settings
from ..core.llm import LLMClient, get_llm
from ..core.vectorstore import SearchResult, VectorStore, get_vectorstore
from ..retrieval.citation_validator import CitationCheck, validate_citations
from ..retrieval.hybrid_search import hybrid_search
from ..retrieval.mmr import mmr_rerank
from ..retrieval.query_analyzer import analyze_query
from ..retrieval.query_expander import QueryExpander
from ..retrieval.reranker import rerank as cross_encoder_rerank

logger = logging.getLogger(__name__)


@dataclass
class ChatResult:
    """Final result returned to the API/UI."""
    answer: str
    chunks: List[SearchResult] = field(default_factory=list)
    citation: Optional[CitationCheck] = None
    expanded_queries: List[str] = field(default_factory=list)
    intent: str = "general"
    used_reranker: bool = False
    no_context: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "answer": self.answer,
            "chunks": [
                {
                    "chunk_id": c.chunk_id,
                    "page_num": c.metadata.get("page_num"),
                    "section_heading": c.metadata.get("section_heading"),
                    "snippet": (c.text[:280] + "...") if len(c.text) > 280 else c.text,
                    "score": round(c.score, 4),
                }
                for c in self.chunks
            ],
            "citation": (
                {
                    "confidence": self.citation.confidence,
                    "cited_pages": self.citation.cited_pages,
                    "valid_pages": self.citation.valid_pages,
                    "invalid_pages": self.citation.invalid_pages,
                    "notes": self.citation.notes,
                }
                if self.citation else None
            ),
            "expanded_queries": self.expanded_queries,
            "intent": self.intent,
            "used_reranker": self.used_reranker,
            "no_context": self.no_context,
        }


class ChatOrchestrator:
    def __init__(
        self,
        store: Optional[VectorStore] = None,
        llm: Optional[LLMClient] = None,
        expander: Optional[QueryExpander] = None,
        settings=None,
    ):
        self.settings = settings or get_settings()
        self.store = store or get_vectorstore()
        self.llm = llm or get_llm()
        self.expander = expander or QueryExpander(self.llm, self.settings)

    # ---------------------------------------------------------- retrieval

    def _retrieve(
        self, doc_id: str, question: str, deep: bool
    ) -> tuple[List[SearchResult], List[str], str, bool]:
        """Run the retrieval pipeline. Returns (chunks, expanded, intent, used_reranker)."""
        rag = self.settings.rag
        qa = analyze_query(question)

        if rag.use_query_expansion:
            expanded = self.expander.expand(question)
        else:
            expanded = [question]

        results, q_emb, c_embs = hybrid_search(
            doc_id=doc_id,
            queries=expanded,
            dense_k=rag.dense_top_k,
            sparse_k=rag.sparse_top_k,
            final_k=max(rag.final_top_k * 2, rag.final_top_k + 4),
            store=self.store,
        )

        if not results:
            return [], expanded, qa.intent, False

        # MMR (always on)
        diverse = mmr_rerank(
            candidates=results,
            candidate_embeddings=c_embs,
            query_embedding=q_emb or [],
            k=rag.final_top_k,
            lambda_mult=rag.mmr_lambda,
        )

        used_reranker = False
        if deep or rag.use_reranker:
            diverse = cross_encoder_rerank(question, diverse, top_k=rag.final_top_k)
            used_reranker = True

        return diverse, expanded, qa.intent, used_reranker

    # -------------------------------------------------------- context build

    @staticmethod
    def _build_context(chunks: List[SearchResult]) -> str:
        blocks: List[str] = []
        for c in chunks:
            page = c.metadata.get("page_num", "?")
            heading = c.metadata.get("section_heading")
            header = f"[chunk {c.chunk_id} | Page {page}"
            if heading:
                header += f" | Section: {heading}"
            header += "]"
            blocks.append(f"{header}\n{c.text}")
        return "\n\n---\n\n".join(blocks)

    # ---------------------------------------------------------- public API

    def answer(
        self,
        doc_id: str,
        question: str,
        deep: bool = False,
        reply_lang: str = "en",
    ) -> ChatResult:
        chunks, expanded, intent, used_re = self._retrieve(doc_id, question, deep)

        if not chunks:
            msg = (
                "I can't find anything relevant in this document for that "
                "question. Try rephrasing or asking about a specific clause, "
                "date, or party."
            )
            return ChatResult(
                answer=msg, chunks=[], expanded_queries=expanded,
                intent=intent, no_context=True,
            )

        context = self._build_context(chunks)
        messages = [
            {"role": "system", "content": CHAT_SYSTEM},
            {
                "role": "user",
                "content": build_chat_user_message(question, context, reply_lang),
            },
        ]
        answer_text = self.llm.complete(
            messages,
            max_tokens=self.settings.llm.max_tokens,
            temperature=self.settings.llm.chat_temperature,
        )
        citation = validate_citations(answer_text, chunks)

        return ChatResult(
            answer=answer_text,
            chunks=chunks,
            citation=citation,
            expanded_queries=expanded,
            intent=intent,
            used_reranker=used_re,
        )

    async def stream_answer(
        self,
        doc_id: str,
        question: str,
        deep: bool = False,
        reply_lang: str = "en",
    ) -> AsyncIterator[Dict[str, Any]]:
        """
        Streaming variant. Yields a sequence of dicts:
          { "event": "meta",   "intent": ..., "expanded": [...], "chunks": [...], "used_reranker": ... }
          { "event": "token",  "text": "..." }   ← repeated
          { "event": "done",   "citation": {...} }
        """
        chunks, expanded, intent, used_re = self._retrieve(doc_id, question, deep)

        yield {
            "event": "meta",
            "intent": intent,
            "expanded_queries": expanded,
            "used_reranker": used_re,
            "chunks": [
                {
                    "chunk_id": c.chunk_id,
                    "page_num": c.metadata.get("page_num"),
                    "section_heading": c.metadata.get("section_heading"),
                    "snippet": (c.text[:240] + "...") if len(c.text) > 240 else c.text,
                    "score": round(c.score, 4),
                }
                for c in chunks
            ],
        }

        if not chunks:
            msg = (
                "I can't find anything relevant in this document for that "
                "question. Try rephrasing or asking about a specific clause, "
                "date, or party."
            )
            yield {"event": "token", "text": msg}
            yield {"event": "done", "citation": None, "no_context": True}
            return

        context = self._build_context(chunks)
        messages = [
            {"role": "system", "content": CHAT_SYSTEM},
            {
                "role": "user",
                "content": build_chat_user_message(question, context, reply_lang),
            },
        ]

        full_answer = []
        async for fragment in self.llm.stream(
            messages,
            max_tokens=self.settings.llm.max_tokens,
            temperature=self.settings.llm.chat_temperature,
        ):
            full_answer.append(fragment)
            yield {"event": "token", "text": fragment}

        final = "".join(full_answer)
        citation = validate_citations(final, chunks)
        yield {
            "event": "done",
            "citation": {
                "confidence": citation.confidence,
                "cited_pages": citation.cited_pages,
                "valid_pages": citation.valid_pages,
                "invalid_pages": citation.invalid_pages,
                "notes": citation.notes,
            },
            "no_context": False,
        }


_singleton: Optional[ChatOrchestrator] = None


def get_chat() -> ChatOrchestrator:
    global _singleton
    if _singleton is None:
        _singleton = ChatOrchestrator()
    return _singleton
