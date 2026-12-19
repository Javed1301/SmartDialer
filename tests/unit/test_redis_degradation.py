"""Unit tests verifying graceful degradation when Redis is unreachable."""
from datetime import datetime, timezone

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from smartdialer.api.app import create_app
from smartdialer.api.dependencies import AppContainer, set_container
from smartdialer.core.config import get_settings
from smartdialer.core.security import UserRole, create_access_token
from smartdialer.domain.enums import AgentStatus
from smartdialer.infrastructure.redis import (
    AgentPresenceStore,
    RedisCache,
    RedisClientManager,
    RedisRateLimiter,
)


@pytest.mark.asyncio
async def test_redis_primitives_fail_safe_when_unreachable():
    # Unused port on localhost with fast timeout
    mgr = RedisClientManager("redis://127.0.0.1:16399/0", socket_timeout=0.1, socket_connect_timeout=0.1)
    try:
        assert await mgr.ping() is False

        presence = AgentPresenceStore(mgr)
        assert await presence.record_heartbeat(1, 10, AgentStatus.AVAILABLE.value) is False
        assert await presence.count_fresh_available(1, 45) is None

        limiter = RedisRateLimiter(mgr)
        rl = await limiter.check("dialer_run", "u1", limit=5, window_seconds=60)
        assert rl.allowed is True
        assert rl.degraded is True

        cache = RedisCache(mgr)
        assert await cache.set_json("k1", {"ok": True}, ttl_seconds=5) is False
        assert await cache.get_json("k1") is None
    finally:
        await mgr.close()


@pytest_asyncio.fixture
async def degraded_redis_client(async_engine, session_factory):
    container = AppContainer()
    container.engine = async_engine
    container.session_factory = session_factory
    container.lease_service.session_factory = session_factory
    container.event_processor.session_factory = session_factory
    container.call_allocator.session_factory = session_factory
    container.safety_controller.session_factory = session_factory
    container.recovery_service.session_factory = session_factory
    container.outbox_dispatcher.session_factory = session_factory
    container.read_only_telemetry._session_factory = session_factory
    container.alert_sink._session_factory = session_factory

    bad_redis = RedisClientManager("redis://127.0.0.1:16399/0", socket_timeout=0.1, socket_connect_timeout=0.1)
    container.redis_manager = bad_redis
    container.agent_presence = AgentPresenceStore(bad_redis)
    container.rate_limiter = RedisRateLimiter(bad_redis)
    container.redis_cache = RedisCache(bad_redis)
    set_container(container)

    token = create_access_token("test-admin", UserRole.ADMIN, get_settings().jwt_secret)
    app = create_app()
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {token}"},
    ) as client:
        yield client
    await bad_redis.close()


@pytest.mark.asyncio
async def test_api_degrades_gracefully_and_dialing_continues_without_redis(degraded_redis_client: AsyncClient):
    # 1. /health/ready reports 200 DEGRADED (database ok, redis degraded)
    ready = await degraded_redis_client.get("/health/ready")
    assert ready.status_code == 200
    body = ready.json()
    assert body["status"] == "DEGRADED"
    assert body["database"] == "ok"
    assert body["redis"] == "degraded"

    # 2. Campaign + Agent + Borrower + Dialer cycle still work safely on DB alone
    camp_id = (
        await degraded_redis_client.post("/api/campaigns", json={"name": "NoRedis Camp"})
    ).json()["id"]
    await degraded_redis_client.post(
        "/api/agents",
        json={"name": "Agent Fallback", "campaign_id": camp_id, "status": "AVAILABLE"},
    )
    await degraded_redis_client.post(
        "/api/borrowers",
        json={"campaign_id": camp_id, "name": "Borrower X", "phone_number": "+15550009999"},
    )

    presence = await degraded_redis_client.get(f"/api/agents/presence/{camp_id}")
    assert presence.status_code == 200
    assert presence.json()["source"] == "database_fallback"
    assert presence.json()["fresh_available_agents"] == 1

    run = await degraded_redis_client.post("/api/dialer/run", json={"campaign_id": camp_id})
    assert run.status_code == 200
    assert run.json()["allocated_calls"] == 1
