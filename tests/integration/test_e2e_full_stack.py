"""Full-stack E2E integration test against live PostgreSQL 16 + Redis 7."""
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from smartdialer.api.app import create_app
from smartdialer.api.dependencies import AppContainer, set_container
from smartdialer.core.config import Settings, get_settings
from smartdialer.core.security import UserRole, create_access_token
from smartdialer.domain.models import Base, CallRecord, MLPredictionRecord
from smartdialer.infrastructure.redis import RedisClientManager

POSTGRES_TEST_URL = os.getenv("POSTGRES_TEST_URL")
REDIS_TEST_URL = os.getenv("REDIS_TEST_URL", "redis://localhost:6379/15")


@pytest_asyncio.fixture
async def e2e_env():
    if not POSTGRES_TEST_URL:
        pytest.skip("POSTGRES_TEST_URL not set")

    redis_mgr = RedisClientManager(REDIS_TEST_URL, socket_timeout=1.0, socket_connect_timeout=1.0)
    if not await redis_mgr.ping():
        await redis_mgr.close()
        pytest.skip(f"Redis not reachable at {REDIS_TEST_URL}")
    await redis_mgr.client.flushdb()
    await redis_mgr.close()

    engine = create_async_engine(POSTGRES_TEST_URL, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False, autoflush=False)
    settings = Settings(database_url=POSTGRES_TEST_URL, redis_url=REDIS_TEST_URL, llm_provider="deterministic")

    container = AppContainer(database_url=POSTGRES_TEST_URL)
    container.engine = engine
    container.session_factory = session_factory
    container.lease_service.session_factory = session_factory
    container.event_processor.session_factory = session_factory
    container.call_allocator.session_factory = session_factory
    container.safety_controller.session_factory = session_factory
    container.recovery_service.session_factory = session_factory
    container.outbox_dispatcher.session_factory = session_factory
    container.read_only_telemetry._session_factory = session_factory
    container.alert_sink._session_factory = session_factory
    container.agentic_service.session_factory = session_factory
    container.agentic_service.toolbox._session_factory = session_factory
    container.agentic_service.checkpointer.session_factory = session_factory
    container.approval_service.session_factory = session_factory
    container.redis_manager = RedisClientManager(REDIS_TEST_URL)
    from smartdialer.infrastructure.redis import AgentPresenceStore, RedisCache, RedisRateLimiter
    container.agent_presence = AgentPresenceStore(container.redis_manager)
    container.rate_limiter = RedisRateLimiter(container.redis_manager)
    container.redis_cache = RedisCache(container.redis_manager)
    set_container(container)

    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, container, session_factory, settings

    await container.redis_manager.close()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest.mark.asyncio
async def test_e2e_full_stack_pg_redis_ml_outbox_webhook_agent_hitl(e2e_env):
    client, container, session_factory, settings = e2e_env
    admin_tok = create_access_token("e2e-admin", UserRole.ADMIN, settings.jwt_secret)
    viewer_tok = create_access_token("e2e-viewer", UserRole.VIEWER, settings.jwt_secret)
    admin_h = {"Authorization": f"Bearer {admin_tok}"}
    viewer_h = {"Authorization": f"Bearer {viewer_tok}"}

    # 1. /health/ready confirms PG + Redis ok
    ready = await client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.json()["database"] == "ok"
    assert ready.json()["redis"] == "ok"

    # 2. Seed campaign, agent (with heartbeat in Redis), and borrower
    camp_id = (
        await client.post(
            "/api/campaigns",
            json={"name": f"E2E Camp {uuid.uuid4().hex[:6]}", "dialing_mode": "PREDICTIVE", "max_concurrent_calls": 5},
            headers=admin_h,
        )
    ).json()["id"]
    agent_id = (
        await client.post(
            "/api/agents",
            json={"name": "E2E Agent 1", "campaign_id": camp_id, "status": "AVAILABLE"},
            headers=admin_h,
        )
    ).json()["id"]
    await client.post(f"/api/agents/{agent_id}/heartbeat", headers=admin_h)
    pres = await client.get(f"/api/agents/presence/{camp_id}", headers=viewer_h)
    assert pres.json()["source"] == "redis"
    assert pres.json()["fresh_available_agents"] == 1

    await client.post(
        "/api/borrowers",
        json={"campaign_id": camp_id, "name": "E2E Debtor", "phone_number": "+15557778888"},
        headers=admin_h,
    )

    # 3. Execute 1 dialer cycle -> ML prediction logged + call allocated
    run = await client.post("/api/dialer/run", json={"campaign_id": camp_id}, headers=admin_h)
    assert run.status_code == 200
    assert run.json()["allocated_calls"] == 1
    call_id = run.json()["allocated_call_ids"][0]

    # 4. Outbox dispatcher submits call -> INITIATED
    dispatched = await container.outbox_dispatcher.process_batch()
    assert len(dispatched) == 1 and dispatched[0].status == "PUBLISHED"

    async with session_factory() as session:
        call = (await session.execute(select(CallRecord).where(CallRecord.id == call_id))).scalar_one()
        provider_call_id = call.provider_call_id

    # 5. Deliver HMAC-signed ANSWERED -> COMPLETED webhooks -> ML outcome backfilled!
    for idx, ev_type in enumerate(("ANSWERED", "COMPLETED"), start=1):
        payload = {
            "event_id": f"e2e_evt_{idx}_{uuid.uuid4().hex[:6]}",
            "provider_call_id": provider_call_id,
            "event_type": ev_type,
            "talk_time": 12.0 if ev_type == "COMPLETED" else 0.0,
        }
        raw = json.dumps(payload).encode("utf-8")
        mac = hmac.new(settings.webhook_secret_mock_a.encode("utf-8"), raw, hashlib.sha256).hexdigest()
        w_resp = await client.post(
            "/api/providers/mock_a/events",
            content=raw,
            headers={"Content-Type": "application/json", "X-Provider-Signature": f"sha256={mac}"},
        )
        assert w_resp.status_code == 200

    async with session_factory() as session:
        ml_row = (
            await session.execute(select(MLPredictionRecord).where(MLPredictionRecord.call_id == call_id))
        ).scalar_one()
        assert ml_row.actual_answered is True

    # 6. Trigger escalation via stale/missing agents -> LangGraph -> HITL -> Approve (403 for viewer, 200 for admin)
    await client.post(f"/api/agents/{agent_id}/status", json={"status": "AVAILABLE"}, headers=admin_h)
    await client.post(f"/api/agents/{agent_id}/status", json={"status": "OFFLINE"}, headers=admin_h)
    inv = await client.post("/api/agentic/investigate", json={"campaign_id": camp_id}, headers=admin_h)
    assert inv.status_code == 200
    assert inv.json()["disposition"] == "ESCALATED_HITL"

    aprs = (await client.get("/api/approvals?status=PENDING", headers=viewer_h)).json()["items"]
    assert len(aprs) == 1
    apr_id = aprs[0]["approval_id"]

    assert (await client.post(f"/api/approvals/{apr_id}/approve", json={"decision_note": "x"}, headers=viewer_h)).status_code == 403
    ok_apr = await client.post(f"/api/approvals/{apr_id}/approve", json={"decision_note": "E2E verified"}, headers=admin_h)
    assert ok_apr.status_code == 200 and ok_apr.json()["status"] == "APPROVED"
