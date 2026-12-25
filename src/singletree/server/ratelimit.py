"""Request rate limiting: one token bucket per caller, held in this process."""

from __future__ import annotations

import time
from collections.abc import Callable

_SWEEP_EVERY_S = 60.0


class RateLimiter:
    """Allows bursts of `per_minute` requests per key and refills at that rate.

    With several API processes each one keeps its own buckets, so the limit a caller sees is
    `per_minute` times the number of processes its requests reach.
    """

    def __init__(self, per_minute: int, *, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._capacity = float(per_minute)
        self._rate = per_minute / 60.0  # tokens per second
        self._monotonic = monotonic
        self._buckets: dict[str, tuple[float, float]] = {}  # key -> (tokens, measured at)
        self._swept_at = monotonic()

    def take(self, key: str) -> float:
        """Spend one request. Return 0 if it is allowed, else the seconds until one will be."""
        now = self._monotonic()
        tokens = self._level(self._buckets.get(key, (self._capacity, now)), now)
        allowed = tokens >= 1.0
        self._buckets[key] = (tokens - 1.0 if allowed else tokens, now)
        self._forget_full_buckets(now)
        return 0.0 if allowed else (1.0 - tokens) / self._rate

    def _level(self, bucket: tuple[float, float], now: float) -> float:
        tokens, measured_at = bucket
        return min(self._capacity, tokens + (now - measured_at) * self._rate)

    def _forget_full_buckets(self, now: float) -> None:
        """A bucket that has refilled says nothing a missing one does not, so keys that stopped
        calling (revoked ones included) do not pile up."""
        if now - self._swept_at < _SWEEP_EVERY_S:
            return
        self._swept_at = now
        self._buckets = {
            key: bucket
            for key, bucket in self._buckets.items()
            if self._level(bucket, now) < self._capacity
        }
