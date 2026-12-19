"""Live PostgreSQL 16 Integration Tests for OutboxDispatcherService."""
import asyncio
from datetime import datetime, timezone, timedelta
import json
import os
import pytest
import pytest_asyncio
from sqlalchemy import select, func, text
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy.pool import NullPool

from smartdialer.domain.enums import AgentStatus, BorrowerStatus, CallStatus, CampaignStatus, DialingMode, OutboxStatus
from smartdialer.domain.models import Base, Agent, Borrower, Campaign, CallRecord, OutboxEvent
from smartdialer.application.allocation import CallAllocator
from smartdialer.infrastructure.providers.mock_provider_a import MockProviderA
from smartdialer.infrastructure.providers.mock_provider_b import MockProviderB
from smartdialer.infrastructure.providers.registry import TelecomProviderRegistry
from smartdialer.infrastructure.workers.outbox_dispatcher import OutboxDispatcherService

POSTGRES_TEST_URL = os.getenv("POSTGRES_TEST_URL")


@pytest_asyncio.fixture
async def pg_engine():
    """Engine connected to PostgreSQL 16 container."""
    if not POSTGRES_TEST_URL:
        pytest.skip("PostgreSQL 16 integration tests require POSTGRES_TEST_URL environment variable.")

    try:
        engine = create_async_engine(
            POSTGRES_TEST_URL,
            echo=False,
            poolclass=NullPool,
        )
        async with engine.begin() as conn:
            await conn.execute(text("SELECT 1;"))
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
    except Exception as exc:
        pytest.skip(f"PostgreSQL 16 not reachable at {POSTGRES_TEST_URL}: {exc}")

    yield engine

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
    except Exception:
        pass
    await engine.dispose()


@pytest_asyncio.fixture
async def pg_session_factory(pg_engine):
    return async_sessionmaker(
        bind=pg_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )


@pytest.mark.asyncio
async def test_pg_outbox_allocation_atomicity(pg_session_factory):
    """Verify on PostgreSQL 16 that allocation and outbox event commit together atomically."""
    async with pg_session_factory() as session:
        campaign = Campaign(
            name="PG Outbox Campaign",
            status=CampaignStatus.ACTIVE.value,
            dialing_mode=DialingMode.PROGRESSIVE.value,
            max_concurrent_calls=5,
            target_abandonment_rate=0.03,
            max_attempts_per_borrower=3,
            cooldown_period_seconds=3600,
        )
        session.add(campaign)
        await session.commit()
        await session.refresh(campaign)

        agent = Agent(
            campaign_id=campaign.id,
            name="PG Agent 1",
            status=AgentStatus.AVAILABLE.value,
            last_heartbeat_at=datetime.now(timezone.utc),
        )
        borrower = Borrower(
            campaign_id=campaign.id,
            name="PG Borrower 1",
            phone_number="+15551112233",
            status=BorrowerStatus.PENDING.value,
        )
        session.add(agent)
        session.add(borrower)
        await session.commit()

    allocator = CallAllocator(session_factory=pg_session_factory)
    result = await allocator.allocate(campaign_id=campaign.id)

    assert result.success is True
    assert result.call_id is not None
    assert result.outbox_event_id is not None

    async with pg_session_factory() as session:
        call = await session.get(CallRecord, result.call_id)
        assert call.status == CallStatus.RESERVED.value

        outbox = await session.get(OutboxEvent, result.outbox_event_id)
        assert outbox.status == OutboxStatus.PENDING.value
        assert outbox.aggregate_id == str(call.id)


@pytest.mark.asyncio
async def test_pg_concurrent_outbox_dispatch_with_skip_locked(pg_session_factory):
    """
    On live PostgreSQL 16, test 4 concurrent workers claiming 8 pending events.
    Verifies FOR UPDATE SKIP LOCKED partitions rows with zero conflicts or duplicate dispatches.
    """
    campaign_id = None
    async with pg_session_factory() as session:
        campaign = Campaign(
            name="PG Concurrent Campaign",
            status=CampaignStatus.ACTIVE.value,
            dialing_mode=DialingMode.PROGRESSIVE.value,
            max_concurrent_calls=20,
            target_abandonment_rate=0.03,
            max_attempts_per_borrower=3,
            cooldown_period_seconds=3600,
        )
        session.add(campaign)
        await session.commit()
        await session.refresh(campaign)
        campaign_id = campaign.id

        for i in range(8):
            ag = Agent(campaign_id=campaign.id, name=f"PG_Agent_{i}", status=AgentStatus.RESERVED.value, last_heartbeat_at=datetime.now(timezone.utc))
            bo = Borrower(campaign_id=campaign.id, name=f"PG_Borrower_{i}", phone_number=f"+1555999{i:04d}", status=BorrowerStatus.RESERVED.value)
            session.add(ag)
            session.add(bo)
            await session.flush()

            call = CallRecord(
                campaign_id=campaign.id,
                agent_id=ag.id,
                borrower_id=bo.id,
                status=CallStatus.RESERVED.value,
                idempotency_key=f"pg_call_key_{i}",
                provider_name="mock_a",
            )
            session.add(call)
            await session.flush()

            payload = {
                "call_id": call.id,
                "campaign_id": campaign.id,
                "agent_id": ag.id,
                "borrower_id": bo.id,
                "phone_number": bo.phone_number,
                "idempotency_key": call.idempotency_key,
                "provider_name": "mock_a",
            }
            outbox = OutboxEvent(
                aggregate_type="call",
                aggregate_id=str(call.id),
                event_type="DISPATCH_CALL",
                payload=json.dumps(payload),
                status=OutboxStatus.PENDING.value,
            )
            session.add(outbox)

        await session.commit()

    registry = TelecomProviderRegistry()
    registry.register(MockProviderA(name="mock_a", latency_seconds=0.01), set_as_default=True)

    dispatchers = [
        OutboxDispatcherService(session_factory=pg_session_factory, provider_registry=registry, worker_id=f"pg_worker_{w}", batch_size=4)
        for w in range(4)
    ]

    all_res = await asyncio.gather(*(d.process_batch() for d in dispatchers))
    flat_res = [r for sub in all_res for r in sub]

    success_ids = [r.event_id for r in flat_res if r.success]
    assert len(success_ids) == 8
    # Mutually exclusive partitioning: zero duplicate events processed
    assert len(set(success_ids)) == 8

    async with pg_session_factory() as session:
        published_count = (await session.execute(
            select(func.count(OutboxEvent.id)).where(OutboxEvent.status == OutboxStatus.PUBLISHED.value)
        )).scalar_one()
        assert published_count == 8
