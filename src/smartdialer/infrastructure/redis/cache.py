"""Short-TTL Redis JSON cache for read-only telemetry and benchmark payloads."""
import json
import logging
from typing import Any, Optional

from smartdialer.infrastructure.redis.client import RedisClientManager
from smartdialer.metrics.registry import REDIS_ERRORS_TOTAL, REDIS_HITS_TOTAL, REDIS_MISSES_TOTAL

logger = logging.getLogger(__name__)


class RedisCache:
    """Best-effort JSON cache that gracefully falls back to source computation on errors."""

    def __init__(self, redis_manager: RedisClientManager, key_prefix: str = "smartdialer:cache"):
        self._redis = redis_manager
        self._prefix = key_prefix

    def _key(self, key: str) -> str:
        return f"{self._prefix}:{key}"

    async def get_json(self, key: str, namespace: str = "default") -> Optional[Any]:
        try:
            raw = await self._redis.client.get(self._key(key))
            if raw is None:
                REDIS_MISSES_TOTAL.labels(namespace=namespace).inc()
                return None
            REDIS_HITS_TOTAL.labels(namespace=namespace).inc()
            return json.loads(raw)
        except Exception as exc:
            REDIS_ERRORS_TOTAL.labels(operation="cache_get").inc()
            logger.warning("Redis cache get failed (key=%s): %s", key, exc)
            return None

    async def set_json(self, key: str, value: Any, ttl_seconds: int = 5) -> bool:
        try:
            payload = json.dumps(value, default=str)
            await self._redis.client.set(self._key(key), payload, ex=max(1, ttl_seconds))
            return True
        except Exception as exc:
            REDIS_ERRORS_TOTAL.labels(operation="cache_set").inc()
            logger.warning("Redis cache set failed (key=%s): %s", key, exc)
            return False

    async def delete(self, key: str) -> None:
        try:
            await self._redis.client.delete(self._key(key))
        except Exception as exc:
            REDIS_ERRORS_TOTAL.labels(operation="cache_delete").inc()
            logger.warning("Redis cache delete failed (key=%s): %s", key, exc)
