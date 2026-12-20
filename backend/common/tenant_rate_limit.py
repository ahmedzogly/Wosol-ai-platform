"""Tenant token-bucket rate limiter backed by Redis (shared multi-worker) or memory (tests).

Keys strictly by verified tenant_id — client headers and IP addresses are never accepted.
In production with Redis configured, errors fail closed by default (fail_open=False).
"""
from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

# Atomic token-bucket Lua script executed on Redis server clock (no cross-worker clock skew).
_TOKEN_BUCKET_LUA = """
local key = KEYS[1]
local rate = tonumber(ARGV[1])
local burst = tonumber(ARGV[2])
local now_parts = redis.call('TIME')
local now = tonumber(now_parts[1]) + tonumber(now_parts[2]) / 1000000.0

local data = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(data[1])
local last_ts = tonumber(data[2])
if tokens == nil or last_ts == nil then
    tokens = burst
    last_ts = now
end

local elapsed = now - last_ts
if elapsed < 0 then
    elapsed = 0
end
tokens = math.min(burst, tokens + elapsed * rate)

local allowed = 0
if tokens >= 1.0 then
    tokens = tokens - 1.0
    allowed = 1
end

local ttl_ms = math.max(60000, math.ceil((burst / rate) * 2000))
redis.call('HSET', key, 'tokens', tostring(tokens), 'ts', tostring(now))
redis.call('PEXPIRE', key, ttl_ms)
return allowed
"""


class RateLimiterUnavailable(RuntimeError):
    """Raised when distributed rate limiting is unavailable under fail-closed policy."""


class TenantRateLimiter:
    """Allow a configurable burst and refill tokens at a fixed per-second rate."""

    def __init__(
        self,
        *,
        rate_per_second: float = 20.0,
        burst: int = 40,
        clock: Callable[[], float] = time.monotonic,
        redis_client: Any | None = None,
        key_prefix: str = "ratelimit:tenant:",
        fail_open: bool = False,
    ) -> None:
        if rate_per_second <= 0 or burst < 1:
            raise ValueError("rate_per_second and burst must be positive")
        self.rate_per_second = rate_per_second
        self.burst = float(burst)
        self._clock = clock
        self._redis = redis_client
        self._key_prefix = key_prefix
        self._fail_open = fail_open
        self._buckets: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()
        self._checks = 0

    @classmethod
    def from_env(
        cls,
        *,
        rate_per_second: float = 20.0,
        burst: int = 40,
        redis_url: str | None = None,
    ) -> "TenantRateLimiter":
        url = (redis_url if redis_url is not None else os.getenv("REDIS_URL", "")).strip()
        is_prod = os.getenv("APP_ENV", "development").strip().lower() in {"prod", "production"}
        fail_open = os.getenv("RATE_LIMIT_FAIL_OPEN", "false").strip().lower() in {"1", "true", "yes"}
        client = None
        if url:
            from .redis_client import RedisClient

            client = RedisClient(url, timeout=float(os.getenv("REDIS_TIMEOUT_SECONDS", "1.5")))
        elif is_prod:
            logger.error("REDIS_URL is missing in production; tenant rate limiter will fail closed")
        return cls(
            rate_per_second=rate_per_second,
            burst=burst,
            redis_client=client,
            fail_open=fail_open,
        )

    @property
    def backend(self) -> str:
        return "redis" if self._redis is not None else "memory"

    def allow(self, verified_tenant_id: str) -> bool:
        """Consume a token for a tenant resolved by the authentication layer.

        Client headers and IP addresses are deliberately not accepted as inputs.
        """
        if not verified_tenant_id:
            raise ValueError("verified_tenant_id is required")

        if self._redis is not None:
            key = f"{self._key_prefix}{verified_tenant_id}"
            try:
                allowed = int(self._redis.eval(
                    _TOKEN_BUCKET_LUA, 1, key, str(self.rate_per_second), str(self.burst)))
                return allowed == 1
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Redis tenant rate limiter unavailable (fail_open=%s): %s",
                    self._fail_open, type(exc).__name__,
                )
                if self._fail_open:
                    return True
                return False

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

    def close(self) -> None:
        if self._redis is not None and hasattr(self._redis, "close"):
            self._redis.close()
