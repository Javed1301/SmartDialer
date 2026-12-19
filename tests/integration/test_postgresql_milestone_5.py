"""PostgreSQL 16 integration tests for Milestone 5 composite unique index and recovery fencing."""
import asyncio
from datetime import datetime, timezone, timedelta
import os
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy.exc import IntegrityError

from smartdialer.domain.models import Base, Campaign, Agent, Borrower, CallRecord, ProviderEventRecord
from smartdialer.domain.enums import AgentStatus, BorrowerStatus, CallStatus, ProviderEventStatus
from smartdialer.application.events.provider_event_processor import ProviderEventProcessor
from smartdialer.infrastructure.providers.mock_provider_a import MockProviderA
from smartdialer.infrastructure.providers.base import ProviderCallStatus
from smartdialer.infrastructure.providers.registry import TelecomProviderRegistry
from smartdialer.infrastructure.recovery.recovery_service import RecoveryService

POSTGRES_TEST_URL = os.getenv("POSTGRES_TEST_URL")


@pytest_asyncio.fixture
async def pg_session_factory():
    if not POSTGRES_TEST_URL:
        pytest.skip("POSTGRES_TEST_URL environment variable is not set")

    engine = create_async_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False, autoflush=False)
    yield factory

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest.mark.asyncio
async def test_pg_provider_events_composite_unique_index_enforcement(pg_session_factory):
    """Verify live PostgreSQL enforces composite unique index on (provider_name, provider_event_id)."""
    now = datetime.now(timezone.utc)
    processor = ProviderEventProcessor(pg_session_factory)

    async with pg_session_factory() as session:
        campaign = Campaign(name=f"PG_M5_Camp_{now.timestamp()}", status="ACTIVE")
        session.add(campaign)
        await session.flush()

        borrower = Borrower(campaign_id=campaign.id, name="PG Debtor", phone_number="+18005550999")
        session.add(borrower)
        await session.flush()

        call = CallRecord(
            campaign_id=campaign.id,
            borrower_id=borrower.id,
            status=CallStatus.INITIATED.value,
            provider_name="mock_a",
            provider_call_id="call_pg_1",
            idempotency_key=f"key_pg_{now.timestamp()}",
        )
        session.add(call)
        await session.commit()

    payload = {
        "event_id": "evt_pg_unique",
        "provider_call_id": "call_pg_1",
        "event_type": "RINGING",
    }

    # Delivery 1: Applies successfully
    res1 = await processor.ingest_and_process("mock_a", payload)
    assert res1.applied is True
    assert res1.status == ProviderEventStatus.PROCESSED

    # Delivery 2: Sequential duplicate on PostgreSQL is caught by unique index
    res2 = await processor.ingest_and_process("mock_a", payload)
    assert res2.applied is False
    assert res2.status == ProviderEventStatus.DUPLICATE

    # Different provider with same event_id is allowed due to composite key (provider_name, provider_event_id)
    # It will successfully insert a distinct event record (event_id != res1.event_id) and outcome is not DUPLICATE_DELIVERY
    res_diff_provider = await processor.ingest_and_process("mock_b", payload)
    assert res_diff_provider.event_id != res1.event_id
    assert res_diff_provider.outcome != "DUPLICATE_DELIVERY"


@pytest.mark.asyncio
async def test_pg_recovery_fencing_and_reconciliation(pg_session_factory):
    """Verify live PostgreSQL recovery fencing and carrier reconciliation."""
    now = datetime.now(timezone.utc)
    registry = TelecomProviderRegistry()
    mock_a = MockProviderA(name="mock_a", latency_seconds=0.0)
    mock_a._calls_by_provider_id["call_pg_rec_1"] = {"status": ProviderCallStatus.TERMINATED}
    registry.register(mock_a, set_as_default=True)

    recovery = RecoveryService(pg_session_factory, registry, worker_id="pg_rec_worker")

    async with pg_session_factory() as session:
        campaign = Campaign(name=f"PG_Rec_Camp_{now.timestamp()}", status="ACTIVE")
        session.add(campaign)
        await session.flush()

        borrower = Borrower(campaign_id=campaign.id, name="PG Debtor 2", phone_number="+18005550998")
        session.add(borrower)
        await session.flush()

        call = CallRecord(
            campaign_id=campaign.id,
            borrower_id=borrower.id,
            status=CallStatus.SUBMISSION_UNKNOWN.value,
            provider_name="mock_a",
            provider_call_id="call_pg_rec_1",
            idempotency_key=f"key_pg_rec_{now.timestamp()}",
        )
        session.add(call)
        await session.commit()
        call_id = call.id

    sweep = await recovery.run_once(now=now)
    assert sweep.calls_reconciled_terminated == 1

    async with pg_session_factory() as session:
        c_db = (await session.execute(select(CallRecord).where(CallRecord.id == call_id))).scalar_one()
        assert c_db.status in [CallStatus.FAILED.value, CallStatus.CANCELLED.value]
