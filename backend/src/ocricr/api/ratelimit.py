"""Rate limiting per user or API client (Phase 1 plan §5.9, threat T29; ADR 0037).

In-process token buckets: enough for Tier S, where one or two api nodes each enforce their own
limit. Behind ``RateLimiter`` so a shared store can replace it at Tier M without touching routes.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Final, Protocol

MAX_KEYS: Final = 100_000
"""Buckets kept per node; the least recently used are dropped (they would be full anyway)."""


class RateLimiter(Protocol):
    def acquire(self, key: str) -> float | None:
        """Take one request for ``key``: None if allowed, else seconds until one is."""
        ...


class TokenBucketLimiter:
    def __init__(
        self,
        per_minute: int,
        burst: int,
        monotonic: Callable[[], float] = time.monotonic,
        max_keys: int = MAX_KEYS,
    ) -> None:
        if per_minute < 1 or burst < 1:
            raise ValueError("rate and burst must be positive")
        self._rate = per_minute / 60.0
        self._burst = float(burst)
        self._now = monotonic
        self._max_keys = max_keys
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()
        self._lock = threading.Lock()

    def acquire(self, key: str) -> float | None:
        with self._lock:
            now = self._now()
            tokens, last = self._buckets.pop(key, (self._burst, now))
            tokens = min(self._burst, tokens + (now - last) * self._rate)
            wait = None
            if tokens >= 1.0:
                tokens -= 1.0
            else:
                wait = (1.0 - tokens) / self._rate
            self._buckets[key] = (tokens, now)
            while len(self._buckets) > self._max_keys:
                self._buckets.popitem(last=False)
            return wait


class Unlimited:
    """For tests and tools only."""

    def acquire(self, key: str) -> float | None:
        return None
