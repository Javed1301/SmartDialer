"""Redis-backed fixed-window rate limiter with fail-open degradation."""
from dataclasses import dataclass
import logging
import time

from smartdialer.infrastructure.redis.client import RedisClientManager
from smartdialer.metrics.registry import RATE_LIMIT_REJECTED_TOTAL, REDIS_ERRORS_TOTAL

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    remaining: int
    retry_after_seconds: int
    degraded: bool = False


class RedisRateLimiter:
    """Atomic Redis counter rate limiter per (route, client_key)."""

    def __init__(self, redis_manager: RedisClientManager, key_prefix: str = "smartdialer:rl"):
        self._redis = redis_manager
        self._prefix = key_prefix

    async def check(
        self,
        route: str,
        client_key: str,
        limit: int,
        window_seconds: int = 60,
    ) -> RateLimitResult:
        """
        Increment and evaluate request count within the current time bucket.
        Fails open (allowed=True, degraded=True) if Redis is unreachable.
        """
        now_sec = int(time.time())
        bucket = now_sec // window_seconds
        retry_after = window_seconds - (now_sec % window_seconds)
        key = f"{self._prefix}:{route}:{client_key}:{bucket}"

        try:
            async with self._redis.client.pipeline(transaction=True) as pipe:
                pipe.incr(key)
                pipe.expire(key, window_seconds + 2)
                count, _ = await pipe.execute()

            allowed = int(count) <= limit
            remaining = max(0, limit - int(count))
            if not allowed:
                RATE_LIMIT_REJECTED_TOTAL.labels(route=route).inc()
            return RateLimitResult(
                allowed=allowed,
                remaining=remaining,
                retry_after_seconds=0 if allowed else retry_after,
                degraded=False,
            )
        except Exception as exc:
            REDIS_ERRORS_TOTAL.labels(operation="rate_limit").inc()
            logger.warning("Redis rate limiter failed open (route=%s): %s", route, exc)
            return RateLimitResult(
                allowed=True,
                remaining=limit,
                retry_after_seconds=0,
                degraded=True,
            )
