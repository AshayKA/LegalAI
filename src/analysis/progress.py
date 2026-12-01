"""
Lightweight in-memory progress tracker for async uploads.

Single-user local app → an in-process dict is fine. Each running upload
is keyed by `job_id` (returned to the browser immediately after upload).
The Flask route polls `get_state(job_id)` every ~500ms to render the
"Detecting language → Extracting text → Identifying document → Analyzing"
banner.

State is intentionally tiny: stage label, percent, optional doc_id once
ingestion has assigned one, and error if anything failed.
"""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Dict, Optional


STAGES = [
    ("queued",      "Queued",                0),
    ("extracting",  "Extracting text",       15),
    ("chunking",    "Identifying sections",  35),
    ("indexing",    "Indexing for search",   55),
    ("analyzing",   "Analyzing document",    80),
    ("done",        "Done",                  100),
]
_LABELS = {key: label for key, label, _ in STAGES}
_PERCENT = {key: pct for key, _, pct in STAGES}


@dataclass
class JobState:
    job_id: str
    stage: str = "queued"
    label: str = "Queued"
    percent: int = 0
    doc_id: Optional[str] = None       # populated as soon as the doc is created
    matter_id: Optional[str] = None
    filename: Optional[str] = None
    detail: Optional[str] = None       # short status sub-line ("OCR rescuing pages…")
    error: Optional[str] = None
    document_type: Optional[str] = None
    risk_level: Optional[str] = None
    updated_at: float = field(default_factory=time.time)


class ProgressStore:
    def __init__(self):
        self._lock = threading.Lock()
        self._jobs: Dict[str, JobState] = {}

    def new(self, *, filename: str, matter_id: Optional[str]) -> str:
        job_id = uuid.uuid4().hex[:12]
        with self._lock:
            self._jobs[job_id] = JobState(
                job_id=job_id, filename=filename, matter_id=matter_id,
            )
        return job_id

    def update(
        self,
        job_id: str,
        *,
        stage: Optional[str] = None,
        detail: Optional[str] = None,
        doc_id: Optional[str] = None,
        document_type: Optional[str] = None,
        risk_level: Optional[str] = None,
        error: Optional[str] = None,
    ) -> None:
        with self._lock:
            j = self._jobs.get(job_id)
            if not j:
                return
            if stage and stage in _LABELS:
                j.stage = stage
                j.label = _LABELS[stage]
                j.percent = _PERCENT[stage]
            if detail is not None:
                j.detail = detail
            if doc_id:
                j.doc_id = doc_id
            if document_type:
                j.document_type = document_type
            if risk_level:
                j.risk_level = risk_level
            if error:
                j.error = error
                j.stage = "error"
                j.label = "Error"
            j.updated_at = time.time()

    def get(self, job_id: str) -> Optional[JobState]:
        with self._lock:
            return self._jobs.get(job_id)

    def gc(self, max_age_seconds: int = 600) -> None:
        """Drop completed/errored jobs older than max_age_seconds."""
        now = time.time()
        with self._lock:
            stale = [
                jid for jid, j in self._jobs.items()
                if j.stage in ("done", "error") and now - j.updated_at > max_age_seconds
            ]
            for jid in stale:
                del self._jobs[jid]


_singleton: Optional[ProgressStore] = None


def get_progress() -> ProgressStore:
    global _singleton
    if _singleton is None:
        _singleton = ProgressStore()
    return _singleton
