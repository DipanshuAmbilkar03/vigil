"""Rate limiters.

The primary limiter is backed by the shared application database
(``rate_limit_hits``), so counters survive restarts and are shared if the
service ever runs in more than one container. The old in-memory
``SlidingWindowLimiter`` is kept as a fallback if the database is briefly
unavailable, and for tests that construct it directly.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from vigil.db import Repository

logger = logging.getLogger(__name__)


class SlidingWindowLimiter:
    """Allow at most `limit` hits per `window_seconds` for each key (in-process)."""

    def __init__(self, limit: int, window_seconds: float) -> None:
        if limit < 1 or window_seconds <= 0:
            raise ValueError("limit and window_seconds must be positive")
        self.limit = limit
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._last_prune = 0.0

    def _prune(self, hits: deque[float], now: float) -> None:
        cutoff = now - self.window_seconds
        while hits and hits[0] <= cutoff:
            hits.popleft()

    def allow(self, key: str) -> bool:
        """Record a hit for `key` and return False when the window is full."""
        now = time.monotonic()
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            self._prune(hits, now)
            if len(hits) >= self.limit:
                return False
            hits.append(now)
            if now - self._last_prune >= self.window_seconds:
                self._hits = {name: bucket for name, bucket in self._hits.items() if bucket}
                self._last_prune = now
            return True

    def peek(self, key: str) -> bool:
        """Return whether a hit would be allowed, without recording one."""
        now = time.monotonic()
        with self._lock:
            hits = self._hits.get(key)
            if not hits:
                return True
            self._prune(hits, now)
            return len(hits) < self.limit

    def record(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            self._prune(hits, now)
            hits.append(now)

    def clear(self, key: str) -> None:
        with self._lock:
            self._hits.pop(key, None)

    def retry_after(self, key: str) -> int:
        """Seconds until the oldest recorded hit leaves the window."""
        with self._lock:
            hits = self._hits.get(key)
            if not hits:
                return 0
            self._prune(hits, time.monotonic())
            if not hits:
                return 0
            remaining = self.window_seconds - (time.monotonic() - hits[0])
            return max(1, int(remaining) + 1)


class DbSlidingWindowLimiter:
    """Sliding-window limiter persisted in the application database."""

    def __init__(self, repo: Repository, *, bucket: str, limit: int, window_seconds: float) -> None:
        if limit < 1 or window_seconds <= 0:
            raise ValueError("limit and window_seconds must be positive")
        self.repo = repo
        self.bucket = bucket
        self.limit = limit
        self.window_seconds = window_seconds
        self._fallback: SlidingWindowLimiter | None = None

    def _memory(self) -> SlidingWindowLimiter:
        if self._fallback is None:
            self._fallback = SlidingWindowLimiter(self.limit, self.window_seconds)
        return self._fallback

    def allow(self, key: str) -> bool:
        try:
            allowed, _retry = self.repo.rate_allow(
                self.bucket, key, self.limit, int(self.window_seconds)
            )
            return allowed
        except Exception:  # pragma: no cover - DB outage fallback
            logger.warning("rate-limit DB unavailable for bucket %s; using memory", self.bucket)
            return self._memory().allow(key)

    def peek(self, key: str) -> bool:
        try:
            allowed, _retry = self.repo.rate_peek(
                self.bucket, key, self.limit, int(self.window_seconds)
            )
            return allowed
        except Exception:  # pragma: no cover - DB outage fallback
            logger.warning("rate-limit DB unavailable for bucket %s; using memory", self.bucket)
            return self._memory().peek(key)

    def record(self, key: str) -> None:
        try:
            self.repo.rate_record(self.bucket, key)
        except Exception:  # pragma: no cover - DB outage fallback
            logger.warning("rate-limit DB unavailable for bucket %s; using memory", self.bucket)
            self._memory().record(key)

    def clear(self, key: str) -> None:
        try:
            self.repo.rate_clear(self.bucket, key)
        except Exception:  # pragma: no cover - DB outage fallback
            logger.warning("rate-limit DB unavailable for bucket %s; using memory", self.bucket)
            self._memory().clear(key)

    def retry_after(self, key: str) -> int:
        try:
            return self.repo.rate_retry_after(self.bucket, key, int(self.window_seconds))
        except Exception:  # pragma: no cover - DB outage fallback
            logger.warning("rate-limit DB unavailable for bucket %s; using memory", self.bucket)
            return self._memory().retry_after(key)
