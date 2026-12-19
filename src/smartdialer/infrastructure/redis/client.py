"""Async Redis client manager with fast-fail timeouts and graceful degradation."""
import logging
from typing import Optional

import redis.asyncio as aioredis

from smartdialer.metrics.registry import REDIS_ERRORS_TOTAL

logger = logging.getLogger(__name__)


class RedisClientManager:
    """Manages an async Redis connection pool with short timeouts so outages never stall API requests."""

    def __init__(
        self,
        redis_url: str,
        socket_timeout: float = 0.5,
        socket_connect_timeout: float = 0.5,
    ):
        self.redis_url = redis_url
        self.socket_timeout = socket_timeout
        self.socket_connect_timeout = socket_connect_timeout
        self._client: Optional[aioredis.Redis] = None

    @property
    def client(self) -> aioredis.Redis:
        if self._client is None:
            self._client = aioredis.from_url(
                self.redis_url,
                encoding="utf-8",
                decode_responses=True,
                socket_timeout=self.socket_timeout,
                socket_connect_timeout=self.socket_connect_timeout,
                retry_on_timeout=False,
            )
        return self._client

    async def ping(self) -> bool:
        """Return True if Redis responds to PING, False on any connection/timeout error."""
        try:
            return bool(await self.client.ping())
        except Exception as exc:
            REDIS_ERRORS_TOTAL.labels(operation="ping").inc()
            logger.warning("Redis ping failed (degrading gracefully): %s", exc)
            return False

    async def close(self) -> None:
        """Close the underlying Redis client and connection pool."""
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception as exc:
                logger.warning("Error closing Redis client: %s", exc)
            finally:
                self._client = None
