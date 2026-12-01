"""
LLM client wrapper.

Provider-abstracted so you can swap Azure OpenAI → OpenAI → Gemini etc. by
editing the .env file and the `_get_*_client` methods below.

Three call surfaces:
  - complete(messages, **opts)             → sync, returns the full string
  - complete_json(messages, **opts)         → sync, returns a parsed dict
  - stream(messages, **opts)                → async generator of token fragments

The patent project's LLMService is the reference design here. The streaming
path is async; the sync paths run on the regular AzureOpenAI client.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any, AsyncIterator, Dict, List, Optional

import httpx

from ..config import get_settings


def _parse_json_loose(text: str) -> Optional[Dict[str, Any]]:
    """Best-effort JSON extraction from a model reply.

    Tolerates ```json fences and prose wrapped around the object (e.g.
    "Here is the JSON requested: {...}"). Returns None if nothing parses.
    """
    if not text:
        return None
    t = text.strip()
    # strip markdown code fences
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
        t = re.sub(r"\s*```$", "", t).strip()
    try:
        obj = json.loads(t)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        pass
    # scan for the first balanced {...} block, ignoring braces inside strings
    start = t.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(t)):
            c = t[i]
            if in_str:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    in_str = False
                continue
            if c == '"':
                in_str = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    try:
                        obj = json.loads(t[start:i + 1])
                        if isinstance(obj, dict):
                            return obj
                    except json.JSONDecodeError:
                        break
        start = t.find("{", start + 1)
    return None

logger = logging.getLogger(__name__)


class LLMClient:
    """Single-provider LLM gateway (currently Azure OpenAI)."""

    def __init__(self, settings=None):
        self.settings = settings or get_settings()
        self._sync = None
        self._async = None
        self._total_tokens = 0
        self._calls = 0
        self._last_usage: Optional[Dict[str, int]] = None

    # ---------------------------------------------------- client lazy init

    def _get_sync(self):
        if self._sync is not None:
            return self._sync
        provider = self.settings.llm.provider
        if provider in ("genai_hub", "azure_openai"):
            from openai import AzureOpenAI
            if not self.settings.llm.azure_api_key or not self.settings.llm.azure_endpoint:
                raise RuntimeError(
                    "LLM gateway not configured. Set GENAIHUB_API_KEY and "
                    "OPENAI_SDK_ENDPOINT (or AZURE_OPENAI_API_KEY and "
                    "AZURE_OPENAI_ENDPOINT) in .env"
                )
            self._sync = AzureOpenAI(
                api_key=self.settings.llm.azure_api_key,
                api_version=self.settings.llm.azure_api_version,
                azure_endpoint=self.settings.llm.azure_endpoint,
                http_client=httpx.Client(verify=False),
            )
            logger.info(
                "LLM sync client (%s): endpoint=%s deployment=%s api_version=%s",
                provider,
                self.settings.llm.azure_endpoint,
                self.settings.llm.azure_deployment,
                self.settings.llm.azure_api_version,
            )
        elif provider == "gemini":
            # Gemini via its OpenAI-compatible endpoint — same call sites work.
            from openai import OpenAI
            if not self.settings.llm.google_api_key:
                raise RuntimeError(
                    "Gemini not configured. Set GOOGLE_API_KEY (get a free key "
                    "at https://aistudio.google.com/apikey) in .env"
                )
            self._sync = OpenAI(
                api_key=self.settings.llm.google_api_key,
                base_url=self.settings.llm.gemini_base_url,
            )
            logger.info(
                "LLM sync client (gemini): base_url=%s model=%s",
                self.settings.llm.gemini_base_url,
                self.settings.llm.azure_deployment,
            )
        else:
            raise NotImplementedError(
                f"LLM provider {provider!r} not yet supported. "
                f"Add a branch in src/core/llm.py."
            )
        return self._sync

    def _get_async(self):
        if self._async is not None:
            return self._async
        provider = self.settings.llm.provider
        if provider in ("genai_hub", "azure_openai"):
            from openai import AsyncAzureOpenAI
            if not self.settings.llm.azure_api_key or not self.settings.llm.azure_endpoint:
                raise RuntimeError(
                    "LLM gateway not configured. Set GENAIHUB_API_KEY and "
                    "OPENAI_SDK_ENDPOINT (or AZURE_OPENAI_API_KEY and "
                    "AZURE_OPENAI_ENDPOINT) in .env"
                )
            self._async = AsyncAzureOpenAI(
                api_key=self.settings.llm.azure_api_key,
                api_version=self.settings.llm.azure_api_version,
                azure_endpoint=self.settings.llm.azure_endpoint,
                http_client=httpx.AsyncClient(verify=False),
            )
            logger.info(
                "LLM async client (%s): endpoint=%s deployment=%s",
                provider,
                self.settings.llm.azure_endpoint,
                self.settings.llm.azure_deployment,
            )
        elif provider == "gemini":
            from openai import AsyncOpenAI
            if not self.settings.llm.google_api_key:
                raise RuntimeError(
                    "Gemini not configured. Set GOOGLE_API_KEY (get a free key "
                    "at https://aistudio.google.com/apikey) in .env"
                )
            self._async = AsyncOpenAI(
                api_key=self.settings.llm.google_api_key,
                base_url=self.settings.llm.gemini_base_url,
            )
            logger.info(
                "LLM async client (gemini): base_url=%s model=%s",
                self.settings.llm.gemini_base_url,
                self.settings.llm.azure_deployment,
            )
        else:
            raise NotImplementedError(
                f"LLM provider {provider!r} not yet supported (async)."
            )
        return self._async

    # ------------------------------------------------------------ date stamp

    def _with_today(self, messages: List[Dict[str, str]]) -> List[Dict[str, str]]:
        """Prepend today's date to the system message of every request.

        Done here, once, rather than in each prompt file: any feature that
        reasons about time (is this agreement still in force? has this deadline
        passed? when does this licence renew?) needs it, and a model with no
        clock will confidently answer from its training cut-off instead. See
        src/core/clock.py.
        """
        from .clock import today_context
        stamp = today_context()
        out = [dict(m) for m in messages]
        for m in out:
            if m.get("role") == "system":
                m["content"] = f"{stamp}\n\n{m.get('content', '')}"
                return out
        # No system message (some callers send user-only turns) — add one.
        return [{"role": "system", "content": stamp}] + out

    # -------------------------------------------------------------- complete

    def complete(
        self,
        messages: List[Dict[str, str]],
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        response_format: Optional[Dict[str, str]] = None,
    ) -> str:
        client = self._get_sync()
        messages = self._with_today(messages)
        kwargs: Dict[str, Any] = {
            "model": self.settings.llm.azure_deployment,
            "messages": messages,
            "max_tokens": max_tokens or self.settings.llm.max_tokens,
            "temperature": (
                temperature if temperature is not None else self.settings.llm.temperature
            ),
        }
        if response_format:
            kwargs["response_format"] = response_format

        t0 = time.time()
        try:
            response = client.chat.completions.create(**kwargs)
        except Exception as e:
            logger.error("LLM complete failed: %s", e)
            raise
        elapsed_ms = (time.time() - t0) * 1000
        self._calls += 1
        if response.usage:
            self._total_tokens += response.usage.total_tokens
            self._last_usage = {
                "prompt_tokens": int(response.usage.prompt_tokens),
                "completion_tokens": int(response.usage.completion_tokens),
                "total_tokens": int(response.usage.total_tokens),
            }
            logger.info(
                "LLM complete: %.0fms | tokens=%d (p=%d, c=%d)",
                elapsed_ms,
                response.usage.total_tokens,
                response.usage.prompt_tokens,
                response.usage.completion_tokens,
            )
            # Count any "thinking"/reasoning tokens (total - prompt - completion)
            # in the output bucket — that's how providers bill them.
            self._record_usage(
                response.usage.prompt_tokens,
                response.usage.total_tokens - response.usage.prompt_tokens,
            )
        return response.choices[0].message.content or ""

    def complete_json(
        self,
        messages: List[Dict[str, str]],
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Request JSON-mode response and parse it. Robust to occasional stray prose."""
        text = self.complete(
            messages,
            max_tokens=max_tokens,
            temperature=temperature,
            response_format={"type": "json_object"},
        )
        parsed = _parse_json_loose(text)
        if parsed is not None:
            return parsed

        # The model sometimes answers with prose around (or instead of) JSON,
        # e.g. "Here is the JSON requested:". Ask once more, very explicitly.
        logger.warning("LLM JSON parse failed, retrying strictly. Raw: %s", text[:200])
        retry_messages = list(messages) + [{
            "role": "user",
            "content": ("Your previous reply was not valid JSON. Reply again with ONLY "
                        "the raw JSON object — no explanation, no prose, no markdown "
                        "code fences, starting with { and ending with }."),
        }]
        text2 = self.complete(
            retry_messages,
            max_tokens=max_tokens,
            temperature=0.0,
            response_format={"type": "json_object"},
        )
        parsed = _parse_json_loose(text2)
        if parsed is not None:
            return parsed
        logger.error("LLM JSON parse failed after retry. Raw output: %s", text2[:500])
        raise json.JSONDecodeError("Model did not return valid JSON", text2 or "", 0)

    # ----------------------------------------------------------------- stream

    async def stream(
        self,
        messages: List[Dict[str, str]],
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
    ) -> AsyncIterator[str]:
        client = self._get_async()
        messages = self._with_today(messages)
        t0 = time.time()
        first_token_at: Optional[float] = None

        async def _open_stream():
            return await client.chat.completions.create(
                model=self.settings.llm.azure_deployment,
                messages=messages,
                max_tokens=max_tokens or self.settings.llm.max_tokens,
                temperature=(
                    temperature if temperature is not None else self.settings.llm.temperature
                ),
                stream=True,
                stream_options={"include_usage": True},
            )

        # Transient upstream connection errors are common; retry once, then fall
        # back to a normal (non-streamed) completion so the user still gets an answer.
        try:
            response = await _open_stream()
        except Exception as e:
            logger.warning("LLM stream init failed (%s) — retrying once", e)
            try:
                await asyncio.sleep(1.0)
                response = await _open_stream()
            except Exception as e2:
                logger.error("LLM stream init failed twice (%s) — using non-streaming fallback", e2)
                try:
                    text = await asyncio.to_thread(
                        self.complete, messages, max_tokens, temperature)
                    if text:
                        yield text
                        return
                except Exception:
                    logger.exception("Non-streaming fallback also failed")
                yield ("\n\n[Sorry — the AI service didn't respond just now. "
                       "Please try asking again.]")
                return

        self._last_usage = None
        async for event in response:
            if not event.choices:
                if getattr(event, "usage", None):
                    u = event.usage
                    if u and getattr(u, "total_tokens", None):
                        self._total_tokens += u.total_tokens
                        self._last_usage = {
                            "prompt_tokens": int(u.prompt_tokens),
                            "completion_tokens": int(u.completion_tokens),
                            "total_tokens": int(u.total_tokens),
                        }
                        self._record_usage(
                            u.prompt_tokens, u.total_tokens - u.prompt_tokens
                        )
                continue
            delta = event.choices[0].delta
            fragment = getattr(delta, "content", None) or ""
            if not fragment:
                continue
            if first_token_at is None:
                first_token_at = time.time()
                logger.info(
                    "LLM stream first-token in %.0fms", (first_token_at - t0) * 1000
                )
            yield fragment

        self._calls += 1
        total_ms = (time.time() - t0) * 1000
        logger.info("LLM stream done: %.0fms total", total_ms)

    # --------------------------------------------------------------- helpers

    def _record_usage(self, prompt_tokens: int, completion_tokens: int) -> None:
        """Best-effort: log this call to the usage/cost ledger."""
        try:
            from .usage import get_usage
            get_usage().record(
                self.settings.llm.azure_deployment,
                int(prompt_tokens or 0), int(completion_tokens or 0),
            )
        except Exception:
            pass

    def get_stats(self) -> Dict[str, Any]:
        return {
            "calls": self._calls,
            "total_tokens": self._total_tokens,
            "last_usage": self._last_usage,
        }


_singleton: Optional[LLMClient] = None


def get_llm() -> LLMClient:
    global _singleton
    if _singleton is None:
        _singleton = LLMClient()
    return _singleton
