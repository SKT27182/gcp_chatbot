"""In-process per-uid token bucket (cheap rate limit for a single Cloud Run instance)."""

from __future__ import annotations

import time
from collections import defaultdict


class TokenBucket:
    def __init__(self, *, rate: float, burst: int) -> None:
        self._rate = rate
        self._burst = burst
        self._tokens: dict[str, float] = defaultdict(lambda: float(burst))
        self._updated: dict[str, float] = defaultdict(time.monotonic)

    def allow(self, key: str, *, cost: float = 1.0) -> bool:
        now = time.monotonic()
        elapsed = now - self._updated[key]
        self._tokens[key] = min(self._burst, self._tokens[key] + elapsed * self._rate)
        self._updated[key] = now
        if self._tokens[key] < cost:
            return False
        self._tokens[key] -= cost
        return True
