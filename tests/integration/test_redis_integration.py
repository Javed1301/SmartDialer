"""Live Redis 7 integration tests (skipped cleanly only when REDIS_TEST_URL is not running)."""
from datetime import datetime, timedelta, timezone
import os
import uuid

import pytest
import pytest_asyncio

from smartdialer.domain.enums import AgentStatus
from smartdialer.infrastructure.redis import (
    AgentPresenceStore,
    RedisCache,
    RedisClientManager,
    RedisRateLimiter,
)

REDIS_TEST_URL = os.getenv("REDIS_TEST_URL", "redis://localhost:6379/15")


@pytest_asyncio.fixture
async def live_redis():
    mgr = RedisClientManager(REDIS_TEST_URL, socket_timeout=1.0, socket_connect_timeout=1.0)
    if not await mgr.ping():
        await mgr.close()
        pytest.skip(f"Redis server not reachable at {REDIS_TEST_URL}")
    await mgr.client.flushdb()
    try:
        yield mgr
    finally:
        await mgr.client.flushdb()
        await mgr.close()


@pytest.mark.asyncio
async def test_live_redis_agent_presence_zset_freshness_and_status(live_redis: RedisClientManager):
    prefix = f"test_{uuid.uuid4().hex[:8]}"
    store = AgentPresenceStore(live_redis, key_prefix=prefix)
    now = datetime.now(timezone.utc)

    # Agent 1: fresh & AVAILABLE
    assert await store.record_heartbeat(1, 101, AgentStatus.AVAILABLE.value, timestamp=now) is True
    # Agent 2: stale (120s ago) & AVAILABLE
    assert await store.record_heartbeat(1, 102, AgentStatus.AVAILABLE.value, timestamp=now - timedelta(seconds=120)) is True
    # Agent 3: fresh & PAUSED
    assert await store.record_heartbeat(1, 103, AgentStatus.PAUSED.value, timestamp=now) is True

    count = await store.count_fresh_available(1, heartbeat_timeout_seconds=45, now=now)
    assert count == 1

    # Transition Agent 1 to CONNECTED -> fresh available becomes 0
    assert await store.update_status(1, 101, AgentStatus.CONNECTED.value) is True
    assert await store.count_fresh_available(1, heartbeat_timeout_seconds=45, now=now) == 0


@pytest.mark.asyncio
async def test_live_redis_rate_limiter_enforces_limit(live_redis: RedisClientManager):
    prefix = f"rl_{uuid.uuid4().hex[:8]}"
    limiter = RedisRateLimiter(live_redis, key_prefix=prefix)

    r1 = await limiter.check("dialer_run", "user1", limit=2, window_seconds=60)
    r2 = await limiter.check("dialer_run", "user1", limit=2, window_seconds=60)
    r3 = await limiter.check("dialer_run", "user1", limit=2, window_seconds=60)

    assert r1.allowed is True and r1.remaining == 1 and r1.degraded is False
    assert r2.allowed is True and r2.remaining == 0 and r2.degraded is False
    assert r3.allowed is False and r3.remaining == 0 and r3.retry_after_seconds >= 1


@pytest.mark.asyncio
async def test_live_redis_cache_hit_miss_and_delete(live_redis: RedisClientManager):
    prefix = f"cache_{uuid.uuid4().hex[:8]}"
    cache = RedisCache(live_redis, key_prefix=prefix)

    assert await cache.get_json("bench:a") is None
    assert await cache.set_json("bench:a", {"scenario": "a", "safe": True}, ttl_seconds=10) is True
    assert await cache.get_json("bench:a") == {"scenario": "a", "safe": True}
    await cache.delete("bench:a")
    assert await cache.get_json("bench:a") is None
