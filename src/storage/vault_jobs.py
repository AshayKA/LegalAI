"""
Vault intake job tracker — one batch, many files, live per-file status.

The old intake did all the work inside the POST and merged every selected file
into a single record. That broke as soon as you picked several unrelated
documents, and a large batch blew past the gunicorn timeout with the browser
still spinning. Now the upload returns a `batch_id` immediately and a worker
thread processes the files ONE AT A TIME, each becoming its own vault record.

State is in-process, which is correct for this deployment: gunicorn runs a
single worker with threads (see gunicorn.conf.py), so every poll reaches the
same memory as the worker. Moving to multiple workers would need a shared store.
"""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

# The stages the brief asks the user to be able to see (§13).
STAGES = [
    ("queued",     "Queued",         0),
    ("uploading",  "Uploading",      5),
    ("processing", "Processing",     20),
    ("ocr",        "Reading pages",  40),
    ("indexing",   "Indexing",       65),
    ("ai",         "AI filing",      80),
    ("indexed",    "Indexed",        100),
    ("duplicate",  "Already indexed", 100),
    ("review",     "Ready to check", 100),
    ("error",      "Error",          100),
    ("skipped",    "Skipped",        100),
]
_LABEL = {k: l for k, l, _ in STAGES}
_PCT = {k: p for k, _, p in STAGES}


@dataclass
class FileJob:
    idx: int
    name: str
    size: int
    stage: str = "queued"
    label: str = "Queued"
    percent: int = 0
    detail: str = ""
    doc: Optional[Dict[str, Any]] = None      # the vault record once filed
    existing: Optional[Dict[str, Any]] = None  # the match, when already indexed
    similarity: int = 0
    error: str = ""
    tokens_used: int = 0
    ai_used: bool = False                     # did this file cost an AI call?
    updated_at: float = field(default_factory=time.time)
    # Worker-internal, never serialised to the browser.
    tmp_path: str = ""
    sha: str = ""
    group_id: str = ""      # set when the user chooses "add as a new version"
    replaces: str = ""      # doc id to remove when the user chooses "replace"

    def as_dict(self) -> Dict[str, Any]:
        return {
            "idx": self.idx, "name": self.name, "size": self.size,
            "stage": self.stage, "label": self.label, "percent": self.percent,
            "detail": self.detail, "doc": self.doc, "existing": self.existing,
            "similarity": self.similarity, "error": self.error,
            "tokens_used": self.tokens_used, "ai_used": self.ai_used,
        }


@dataclass
class Batch:
    id: str
    user_id: str
    items: List[FileJob]
    created_at: float = field(default_factory=time.time)
    finished: bool = False

    def as_dict(self) -> Dict[str, Any]:
        done = sum(1 for i in self.items
                   if i.stage in ("indexed", "review", "error", "skipped", "duplicate"))
        return {
            "batch_id": self.id,
            "items": [i.as_dict() for i in self.items],
            "done": done, "total": len(self.items),
            "finished": self.finished,
            "tokens_used": sum(i.tokens_used for i in self.items),
        }


class JobStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._batches: Dict[str, Batch] = {}

    def new(self, user_id: str, files: List[Dict[str, Any]]) -> Batch:
        bid = "b_" + uuid.uuid4().hex[:12]
        items = [FileJob(idx=i, name=f["name"], size=f["size"])
                 for i, f in enumerate(files)]
        b = Batch(id=bid, user_id=user_id, items=items)
        with self._lock:
            self._batches[bid] = b
        return b

    def get(self, bid: str) -> Optional[Batch]:
        with self._lock:
            return self._batches.get(bid)

    def item(self, bid: str, idx: int) -> Optional[FileJob]:
        b = self.get(bid)
        if not b or idx >= len(b.items):
            return None
        return b.items[idx]

    def update(self, bid: str, idx: int, *, stage: Optional[str] = None,
               detail: Optional[str] = None, **fields: Any) -> None:
        with self._lock:
            j = self.item(bid, idx)
            if not j:
                return
            if stage and stage in _LABEL:
                j.stage, j.label, j.percent = stage, _LABEL[stage], _PCT[stage]
            if detail is not None:
                j.detail = detail
            for k, v in fields.items():
                if hasattr(j, k) and v is not None:
                    setattr(j, k, v)
            j.updated_at = time.time()

    def finish(self, bid: str) -> None:
        with self._lock:
            b = self._batches.get(bid)
            if b:
                b.finished = True

    def gc(self, max_age_seconds: int = 1800) -> None:
        now = time.time()
        with self._lock:
            stale = [k for k, b in self._batches.items()
                     if b.finished and now - b.created_at > max_age_seconds]
            for k in stale:
                del self._batches[k]


_singleton: Optional[JobStore] = None


def get_jobs() -> JobStore:
    global _singleton
    if _singleton is None:
        _singleton = JobStore()
    return _singleton
