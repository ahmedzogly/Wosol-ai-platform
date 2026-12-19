"""Process-local token-bucket limits keyed only by an authenticated tenant ID."""
from __future__ import annotations

import threading
import time
from collections.abc import Callable


class TenantRateLimiter:
    """Allow a configurable burst and refill tokens at a fixed per-second rate."""

    def __init__(self, *, rate_per_second: float = 20.0, burst: int = 40,
                 clock: Callable[[], float] = time.monotonic) -> None:
        if rate_per_second <= 0 or burst < 1:
            raise ValueError("rate_per_second and burst must be positive")
        self.rate_per_second = rate_per_second
        self.burst = float(burst)
        self._clock = clock
        self._buckets: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()
        self._checks = 0

    def allow(self, verified_tenant_id: str) -> bool:
        """Consume a token for a tenant resolved by the authentication layer.

        Client headers and IP addresses are deliberately not accepted as inputs.
        """
        if not verified_tenant_id:
            raise ValueError("verified_tenant_id is required")

        now = self._clock()
        with self._lock:
            self._checks += 1
            tokens, last_seen = self._buckets.get(
                verified_tenant_id, (self.burst, now))
            elapsed = max(0.0, now - last_seen)
            tokens = min(self.burst, tokens + elapsed * self.rate_per_second)
            allowed = tokens >= 1.0
            if allowed:
                tokens -= 1.0
            self._buckets[verified_tenant_id] = (tokens, now)

            # Expire idle identities periodically to bound memory growth.
            if self._checks % 128 == 0:
                expiry = max(60.0, self.burst / self.rate_per_second * 2)
                stale = [tenant for tenant, (_, seen) in self._buckets.items()
                         if now - seen > expiry]
                for tenant in stale:
                    del self._buckets[tenant]
            return allowed
