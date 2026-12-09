"""Small in-process limiter for the CPU-bound public image endpoint.

The live Modal deployment runs a single container (`max_containers=1`), so a
process-local window is enough to stop one client from monopolising the CPU.
Restarts reset the counters; this is a guardrail, not a billing quota.
"""

from __future__ import annotations

import threading
import time
from collections import deque


class SlidingWindowLimiter:
    """Allow at most `limit` hits per `window_seconds` for each key."""

    def __init__(self, limit: int, window_seconds: float) -> None:
        if limit < 1 or window_seconds <= 0:
            raise ValueError("limit and window_seconds must be positive")
        self.limit = limit
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._last_prune = 0.0

    def allow(self, key: str) -> bool:
        """Record a hit for `key` and return False when the window is full."""
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= self.limit:
                return False
            hits.append(now)
            if now - self._last_prune >= self.window_seconds:
                self._hits = {name: bucket for name, bucket in self._hits.items() if bucket}
                self._last_prune = now
            return True

    def retry_after(self, key: str) -> int:
        """Seconds until the oldest recorded hit leaves the window."""
        with self._lock:
            hits = self._hits.get(key)
            if not hits:
                return 0
            remaining = self.window_seconds - (time.monotonic() - hits[0])
            return max(1, int(remaining) + 1)
