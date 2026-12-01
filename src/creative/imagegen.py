"""
Scene generation with the Gemini image model.

Only ever asked for a text-free, logo-free background. Every call is metered
through src/core/usage.py — the earlier image-model integration (Document Clone)
bypassed metering, which left Admin › Cost & usage under-reporting.
"""
from __future__ import annotations

import base64
import logging
from typing import Optional

import requests

logger = logging.getLogger(__name__)

IMAGE_MODELS = ["gemini-3.1-flash-image", "gemini-2.5-flash-image"]


class SceneError(Exception):
    pass


def _call(parts, aspect: str) -> bytes:
    from ..config import get_settings
    from ..core.usage import get_usage
    key = get_settings().llm.google_api_key
    if not key:
        raise SceneError("No Google API key configured.")
    last = "unknown error"
    for model in IMAGE_MODELS:
        body = {"contents": [{"parts": parts}],
                "generationConfig": {"responseModalities": ["IMAGE"],
                                     "imageConfig": {"aspectRatio": aspect}}}
        try:
            r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                              headers={"x-goog-api-key": key}, json=body, timeout=180)
            j = r.json()
            if r.status_code != 200:
                last = (j.get("error") or {}).get("message", f"HTTP {r.status_code}")[:200]
                logger.warning("Scene model %s failed: %s", model, last)
                continue
            um = j.get("usageMetadata") or {}
            get_usage().record(model, um.get("promptTokenCount", 0),
                               um.get("candidatesTokenCount", 0) or um.get("totalTokenCount", 0))
            cand = (j.get("candidates") or [{}])[0]
            for p in ((cand.get("content") or {}).get("parts") or []):
                d = p.get("inlineData") or p.get("inline_data")
                if d and d.get("data"):
                    return base64.b64decode(d["data"])
            last = f"no image returned ({cand.get('finishReason') or 'no reason given'})"
            logger.warning("Scene model %s: %s", model, last)
        except requests.RequestException as e:
            last = str(e)[:200]
            logger.warning("Scene model %s request failed", model, exc_info=True)
    raise SceneError(last)


def generate_scene(prompt: str, aspect: str) -> bytes:
    return _call([{"text": prompt}], aspect)


def edit_scene(scene_png: bytes, instruction: str, aspect: str) -> bytes:
    return _call([{"text": instruction},
                  {"inline_data": {"mime_type": "image/png", "data": base64.b64encode(scene_png).decode()}}],
                 aspect)
