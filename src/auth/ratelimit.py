"""
Tiny in-memory rate limiter for auth endpoints (brute-force protection).

Single-worker deployment → a process-local sliding-window counter is enough.
If you ever go multi-worker, replace this with a Redis-backed limiter.
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from typing import Deque, Dict


class RateLimiter:
    def __init__(self) -> None:
        self._hits: Dict[str, Deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str, limit: int, window_seconds: int) -> bool:
        """Return True if this hit is allowed; False if over the limit."""
        now = time.time()
        with self._lock:
            dq = self._hits[key]
            cutoff = now - window_seconds
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= limit:
                return False
            dq.append(now)
            return True


_limiter = RateLimiter()


def get_limiter() -> RateLimiter:
    return _limiter
