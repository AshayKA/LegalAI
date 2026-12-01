"""
Embeddings service.

v1: Azure OpenAI (reuses your patent project's API key + endpoint).
Provider abstraction so you can swap to OpenAI direct, Anthropic, or Gemini
later by changing LLM_PROVIDER in .env and adding a branch here.

Persistent file-backed cache (diskcache) keyed by md5(text) so we don't
re-embed the same chunk twice across sessions.
"""
from __future__ import annotations

import hashlib
import logging
import os
import time
from typing import List, Optional

import httpx

from ..config import get_settings

logger = logging.getLogger(__name__)


class EmbeddingsService:
    """Lazy-init embeddings client with persistent cache."""

    def __init__(self, settings=None):
        self.settings = settings or get_settings()
        self._client = None
        self._cache = None
        self._cache_hits = 0
        self._cache_misses = 0
        self._init_cache()

    def _init_cache(self) -> None:
        try:
            import diskcache
            cache_dir = self.settings.storage.cache_dir / "embeddings"
            cache_dir.mkdir(parents=True, exist_ok=True)
            self._cache = diskcache.Cache(directory=str(cache_dir), size_limit=500 * 1024 * 1024)
            logger.info(
                "Embedding cache: diskcache @ %s (%d entries)", cache_dir, len(self._cache)
            )
        except Exception as e:
            logger.warning("diskcache unavailable (%s) — using in-memory dict", e)
            self._cache = {}

    def _get_client(self):
        if self._client is not None:
            return self._client
        provider = self.settings.llm.provider
        if provider in ("genai_hub", "azure_openai"):
            from openai import AzureOpenAI
            if not self.settings.llm.azure_api_key or not self.settings.llm.azure_endpoint:
                raise RuntimeError(
                    "LLM gateway not configured. Set GENAIHUB_API_KEY and "
                    "OPENAI_SDK_ENDPOINT (or AZURE_OPENAI_API_KEY and "
                    "AZURE_OPENAI_ENDPOINT) in .env"
                )
            http_client = httpx.Client(verify=False)  # mirrors patent project
            # Embeddings use their OWN api_version on Volvo GenAI Hub
            # (2025-01-01-preview), distinct from the chat-completion api_version.
            self._client = AzureOpenAI(
                api_key=self.settings.llm.azure_api_key,
                api_version=self.settings.llm.azure_embedding_api_version,
                azure_endpoint=self.settings.llm.azure_endpoint,
                http_client=http_client,
            )
            logger.info(
                "Embeddings client (%s): deployment=%s api_version=%s",
                provider,
                self.settings.llm.azure_embedding_deployment,
                self.settings.llm.azure_embedding_api_version,
            )
        elif provider == "gemini":
            # Gemini embeddings via its OpenAI-compatible endpoint.
            from openai import OpenAI
            if not self.settings.llm.google_api_key:
                raise RuntimeError(
                    "Gemini not configured. Set GOOGLE_API_KEY (get a free key "
                    "at https://aistudio.google.com/apikey) in .env"
                )
            self._client = OpenAI(
                api_key=self.settings.llm.google_api_key,
                base_url=self.settings.llm.gemini_base_url,
            )
            logger.info(
                "Embeddings client (gemini): base_url=%s model=%s",
                self.settings.llm.gemini_base_url,
                self.settings.llm.azure_embedding_deployment,
            )
        else:
            raise NotImplementedError(
                f"Embeddings provider {provider!r} not yet supported. "
                f"Add a branch in src/core/embeddings.py."
            )
        return self._client

    def _record(self, response) -> None:
        """Best-effort: log embedding token usage to the cost ledger."""
        try:
            u = getattr(response, "usage", None)
            if u is not None:
                from .usage import get_usage
                get_usage().record(
                    self.settings.llm.azure_embedding_deployment,
                    int(getattr(u, "prompt_tokens", 0) or 0), 0, kind="embedding",
                )
        except Exception:
            pass

    @staticmethod
    def _key(text: str) -> str:
        return hashlib.md5(text.encode("utf-8")).hexdigest()

    def _cache_get(self, key: str) -> Optional[List[float]]:
        try:
            return self._cache.get(key) if hasattr(self._cache, "get") else self._cache[key]
        except KeyError:
            return None

    def _cache_set(self, key: str, vec: List[float]) -> None:
        try:
            if hasattr(self._cache, "set"):
                self._cache.set(key, vec, expire=30 * 86400)
            else:
                self._cache[key] = vec
        except Exception as e:
            logger.debug("Cache write failed: %s", e)

    def embed_text(self, text: str, use_cache: bool = True) -> List[float]:
        text = text or ""
        key = self._key(text)
        if use_cache:
            cached = self._cache_get(key)
            if cached is not None:
                self._cache_hits += 1
                return cached
        self._cache_misses += 1

        client = self._get_client()
        start = time.time()
        response = client.embeddings.create(
            input=text,
            model=self.settings.llm.azure_embedding_deployment,
        )
        elapsed_ms = (time.time() - start) * 1000
        self._record(response)
        vec = response.data[0].embedding
        logger.debug("embed_text: %d dims in %.0fms", len(vec), elapsed_ms)

        if use_cache:
            self._cache_set(key, vec)
        return vec

    def embed_batch(
        self, texts: List[str], use_cache: bool = True, batch_size: int = 64
    ) -> List[List[float]]:
        """Embed many texts. Reads cache per-text, batches the uncached ones."""
        if not texts:
            return []

        out: List[Optional[List[float]]] = [None] * len(texts)
        to_embed: List[str] = []
        to_embed_idx: List[int] = []

        for i, t in enumerate(texts):
            k = self._key(t or "")
            if use_cache:
                hit = self._cache_get(k)
                if hit is not None:
                    out[i] = hit
                    self._cache_hits += 1
                    continue
            self._cache_misses += 1
            to_embed.append(t or "")
            to_embed_idx.append(i)

        if not to_embed:
            return out  # type: ignore[return-value]

        client = self._get_client()
        for start in range(0, len(to_embed), batch_size):
            batch = to_embed[start : start + batch_size]
            batch_indices = to_embed_idx[start : start + batch_size]
            t0 = time.time()
            response = client.embeddings.create(
                input=batch,
                model=self.settings.llm.azure_embedding_deployment,
            )
            elapsed_ms = (time.time() - t0) * 1000
            self._record(response)
            logger.info("embed_batch: %d texts in %.0fms", len(batch), elapsed_ms)
            for j, data in enumerate(response.data):
                idx = batch_indices[j]
                vec = data.embedding
                out[idx] = vec
                if use_cache:
                    self._cache_set(self._key(batch[j]), vec)

        return out  # type: ignore[return-value]

    def stats(self) -> dict:
        total = self._cache_hits + self._cache_misses
        return {
            "cache_size": len(self._cache) if self._cache is not None else 0,
            "hits": self._cache_hits,
            "misses": self._cache_misses,
            "hit_rate": (self._cache_hits / total) if total else 0,
        }


_singleton: Optional[EmbeddingsService] = None


def get_embeddings() -> EmbeddingsService:
    global _singleton
    if _singleton is None:
        _singleton = EmbeddingsService()
    return _singleton
