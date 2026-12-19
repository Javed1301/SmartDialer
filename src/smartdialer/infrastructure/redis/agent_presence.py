"""Redis-backed hot agent heartbeat & availability tracking (advisory acceleration only)."""
import logging
from datetime import datetime, timezone
from typing import Optional

from smartdialer.domain.enums import AgentStatus
from smartdialer.infrastructure.redis.client import RedisClientManager
from smartdialer.metrics.registry import REDIS_ERRORS_TOTAL, REDIS_HITS_TOTAL, REDIS_MISSES_TOTAL

logger = logging.getLogger(__name__)


class AgentPresenceStore:
    """
    Maintains hot agent heartbeat timestamps in a Redis ZSET and AVAILABLE membership in a SET.

    CRITICAL ARCHITECTURAL INVARIANT:
    This store is an advisory O(log N) performance accelerator for telemetry and presence lookups.
    SafetyController ALWAYS queries authoritative PostgreSQL state before authorizing any call.
    If Redis is unreachable, all methods fail safe and return None / no-op.
    """

    def __init__(self, redis_manager: RedisClientManager, key_prefix: str = "smartdialer"):
        self._redis = redis_manager
        self._prefix = key_prefix

    def _hb_key(self, campaign_id: int) -> str:
        return f"{self._prefix}:campaign:{campaign_id}:heartbeats"

    def _avail_key(self, campaign_id: int) -> str:
        return f"{self._prefix}:campaign:{campaign_id}:available_agents"

    async def record_heartbeat(
        self,
        campaign_id: Optional[int],
        agent_id: int,
        status: str,
        timestamp: Optional[datetime] = None,
    ) -> bool:
        """Update agent heartbeat epoch in ZSET and maintain AVAILABLE set."""
        if campaign_id is None:
            return False
        ts = (timestamp or datetime.now(timezone.utc)).timestamp()
        member = str(agent_id)
        try:
            async with self._redis.client.pipeline(transaction=True) as pipe:
                pipe.zadd(self._hb_key(campaign_id), {member: ts})
                if status == AgentStatus.AVAILABLE.value:
                    pipe.sadd(self._avail_key(campaign_id), member)
                else:
                    pipe.srem(self._avail_key(campaign_id), member)
                await pipe.execute()
            return True
        except Exception as exc:
            REDIS_ERRORS_TOTAL.labels(operation="record_heartbeat").inc()
            logger.warning("Redis record_heartbeat failed (agent=%s): %s", agent_id, exc)
            return False

    async def update_status(
        self,
        campaign_id: Optional[int],
        agent_id: int,
        status: str,
    ) -> bool:
        """Synchronize AVAILABLE set membership on agent status transitions."""
        if campaign_id is None:
            return False
        member = str(agent_id)
        try:
            if status == AgentStatus.AVAILABLE.value:
                await self._redis.client.sadd(self._avail_key(campaign_id), member)
            else:
                await self._redis.client.srem(self._avail_key(campaign_id), member)
            return True
        except Exception as exc:
            REDIS_ERRORS_TOTAL.labels(operation="update_status").inc()
            logger.warning("Redis update_status failed (agent=%s): %s", agent_id, exc)
            return False

    async def count_fresh_available(
        self,
        campaign_id: int,
        heartbeat_timeout_seconds: int = 45,
        now: Optional[datetime] = None,
    ) -> Optional[int]:
        """
        Return count of agents that are BOTH in the AVAILABLE set AND have a fresh heartbeat.
        Returns None if Redis is unavailable or unpopulated for this campaign.
        """
        cutoff = (now or datetime.now(timezone.utc)).timestamp() - heartbeat_timeout_seconds
        try:
            async with self._redis.client.pipeline(transaction=False) as pipe:
                pipe.zrangebyscore(self._hb_key(campaign_id), min=cutoff, max="+inf")
                pipe.smembers(self._avail_key(campaign_id))
                fresh_members, avail_members = await pipe.execute()

            if not fresh_members and not avail_members:
                REDIS_MISSES_TOTAL.labels(namespace="presence").inc()
                return None

            REDIS_HITS_TOTAL.labels(namespace="presence").inc()
            fresh_set = set(fresh_members)
            avail_set = set(avail_members)
            return len(fresh_set & avail_set)
        except Exception as exc:
            REDIS_ERRORS_TOTAL.labels(operation="count_fresh_available").inc()
            logger.warning("Redis count_fresh_available failed (campaign=%s): %s", campaign_id, exc)
            return None
