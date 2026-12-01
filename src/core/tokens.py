"""
Token pricing configuration for the pay-as-you-go wallet.

All token costs, credit packs and reward values live in one admin-editable JSON
file (data/token_config.json) so pricing can change WITHOUT touching code — the
Admin › Token Management page reads and writes this.

Tokens are an abstract billing unit (≈ ₹1 each at the base pack). Feature costs
are a healthy markup over the real Gemini cost (~80–95% gross margin).
"""
from __future__ import annotations

import json
import math
import threading
from pathlib import Path
from typing import Any, Dict, List

from ..config import get_settings

# ---- Defaults (used on first run; then persisted & editable in admin) --------

DEFAULT_FEATURE_COSTS: Dict[str, int] = {
    "review": 18,                    # analyse / review one document
    "compare": 25,                   # compare two documents
    "draft": 35,                     # draft a document (builder)
    "summarize": 8,
    "research": 20,
    "ocr_per_page": 4,               # image-to-text, charged per page
    "translate_per_1000_words": 10,  # translate, charged per ~1000 words
    "catalystgpt": 3,                # per CatalystGPT message
    "voice_per_minute": 5,           # speech-to-text, charged per started minute
    "voice_enhance": 8,              # one AI action on a transcript
    "analyst": 12,                   # one Data Analyst question
    "clone_per_page": 15,            # Document Clone, charged per page
    "vault_per_page": 6,             # legacy flat Vault price (superseded, kept for old configs)
    "vault_index": 3,                # Vault: AI naming/filing, once per document
    "vault_ocr_per_page": 4,         # Vault: only pages with no text layer (photos/scans)
    "creative_new": 40,              # Creative Studio: new post (one AI scene, ~₹3.4 real cost)
    "creative_scene": 25,            # Creative Studio: change / regenerate the AI background
    "creative_render": 5,            # Creative Studio: new words, format or outlet — no AI call
}

# Vault upload limits. Everything a plan might one day cap lives here so the
# admin can change it without a deploy, and so a future subscription tier can
# simply override the block.
DEFAULT_VAULT_LIMITS: Dict[str, Any] = {
    "max_files_per_upload": 20,
    "max_file_mb": 25,
    "max_batch_mb": 100,
    "max_pages_per_doc": 100,
    "max_ai_pages_per_doc": 30,      # cap on billable OCR pages in one document
    "max_uploads_per_day": 100,
    "max_uploads_per_month": 1000,
    "max_ai_pages_per_day": 200,
    "max_storage_mb": 2048,
}

DEFAULT_PACKS: List[Dict[str, Any]] = [
    {"amount_inr": 100,  "tokens": 100,  "bonus": 0,    "label": "Starter"},
    {"amount_inr": 500,  "tokens": 550,  "bonus": 50,   "label": "⭐ Most Popular"},
    {"amount_inr": 1000, "tokens": 1150, "bonus": 150,  "label": "Best Value"},
    {"amount_inr": 2500, "tokens": 3000, "bonus": 500,  "label": "Professional"},
    {"amount_inr": 5000, "tokens": 6500, "bonus": 1500, "label": "Enterprise"},
]

# Reward to the referrer, keyed by the friend's first-recharge amount (₹). Phase 3.
DEFAULT_REFERRAL_REWARDS: Dict[str, int] = {
    "100": 25, "500": 50, "1000": 100, "2500": 250, "5000": 500,
}

DEFAULT_CONFIG: Dict[str, Any] = {
    "feature_costs": DEFAULT_FEATURE_COSTS,
    "welcome_tokens": 40,        # free tokens for a new signup
    "existing_user_grant": 50,   # one-time grant for accounts created before wallets
    "min_recharge_inr": 100,
    "low_balance_threshold": 15,
    "packs": DEFAULT_PACKS,
    "referral_rewards": DEFAULT_REFERRAL_REWARDS,
    "vault_limits": DEFAULT_VAULT_LIMITS,
}

# Friendly labels for the estimate popup.
FEATURE_LABELS: Dict[str, str] = {
    "review": "Document review",
    "compare": "Compare documents",
    "draft": "Draft document",
    "summarize": "Summarize",
    "research": "Legal research",
    "ocr": "Image to text",
    "translate": "Translate",
    "catalystgpt": "CatalystGPT message",
    "voice": "Voice to document",
    "voice_enhance": "AI rewrite",
    "analyst": "Data analysis",
    "clone": "Document clone",
    "vault": "Vault intake",
    "creative_new": "New creative",
    "creative_scene": "New background",
    "creative_render": "Creative edit",
}

_lock = threading.RLock()
_cache: Dict[str, Any] | None = None


def _path() -> Path:
    p = Path(get_settings().storage.sqlite_db_path).parent / "token_config.json"
    return p


def _merge(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Fill in any keys missing from a stored config with defaults."""
    out = json.loads(json.dumps(DEFAULT_CONFIG))
    for k, v in (cfg or {}).items():
        if k == "feature_costs" and isinstance(v, dict):
            out["feature_costs"].update(v)
        elif k == "vault_limits" and isinstance(v, dict):
            out["vault_limits"].update(v)
        else:
            out[k] = v
    return out


def get_config() -> Dict[str, Any]:
    global _cache
    with _lock:
        if _cache is not None:
            return _cache
        p = _path()
        if p.exists():
            try:
                _cache = _merge(json.loads(p.read_text(encoding="utf-8")))
            except (json.JSONDecodeError, OSError):
                _cache = json.loads(json.dumps(DEFAULT_CONFIG))
        else:
            _cache = json.loads(json.dumps(DEFAULT_CONFIG))
            save_config(_cache)
        return _cache


def save_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    global _cache
    with _lock:
        merged = _merge(cfg)
        p = _path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(merged, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)
        _cache = merged
        return merged


def cost(feature: str) -> int:
    return int(get_config()["feature_costs"].get(feature, 0))


def welcome_tokens() -> int:
    return int(get_config().get("welcome_tokens", 40))


def existing_user_grant() -> int:
    return int(get_config().get("existing_user_grant", 50))


def packs() -> List[Dict[str, Any]]:
    return get_config().get("packs", DEFAULT_PACKS)


def vault_limits() -> Dict[str, Any]:
    return get_config().get("vault_limits", DEFAULT_VAULT_LIMITS)


def estimate(feature: str, *, pages: int = 1, words: int | None = None,
             seconds: float | None = None, ocr_pages: int | None = None,
             docs: int | None = None) -> int:
    """Estimated token cost for an action (used by the pre-flight popup)."""
    fc = get_config()["feature_costs"]
    if feature == "ocr":
        return max(1, int(pages)) * int(fc.get("ocr_per_page", 4))
    if feature == "translate":
        units = max(1, math.ceil((words or 500) / 1000))
        return units * int(fc.get("translate_per_1000_words", 10))
    if feature == "vault":
        # Text documents are read locally and cost only the one filing call;
        # photographs and scanned pages are the part that needs the AI.
        n_docs = max(1, int(docs if docs is not None else pages))
        return (n_docs * int(fc.get("vault_index", 3))
                + max(0, int(ocr_pages or 0)) * int(fc.get("vault_ocr_per_page", 4)))
    if feature == "clone":
        return max(1, int(pages)) * int(fc.get("clone_per_page", 15))
    if feature == "voice":
        minutes = max(1, math.ceil((seconds or 60) / 60))
        return minutes * int(fc.get("voice_per_minute", 5))
    return int(fc.get(feature, 0))
