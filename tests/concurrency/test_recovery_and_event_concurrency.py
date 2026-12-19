"""Concurrency tests for parallel webhook ingestion and concurrent recovery workers."""
import asyncio
from datetime import datetime, timezone, timedelta
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smartdialer.domain.enums import AgentStatus, BorrowerStatus, CallStatus, ProviderEventStatus
from smartdialer.domain.models import Agent, Borrower, Campaign, CallRecord, ProviderEventRecord
from smartdialer.application.events.provider_event_processor import ProviderEventProcessor
from smartdialer.infrastructure.providers.base import ProviderCallStatus
from smartdialer.infrastructure.providers.mock_provider_a import MockProviderA
from smartdialer.infrastructure.providers.registry import TelecomProviderRegistry
from smartdialer.infrastructure.recovery.recovery_service import RecoveryService


@pytest.mark.asyncio
async def test_twenty_concurrent_webhook_deliveries_for_same_event(session_factory):
    """Verify that 20 parallel async tasks attempting to insert the exact same event produce 1 success and 19 duplicate outcomes."""
    now = datetime.now(timezone.utc)
    async with session_factory() as session:
        campaign = Campaign(name="Conc_Camp_1", status="ACTIVE", dialing_mode="PROGRESSIVE")
        session.add(campaign)
        await session.flush()

        borrower = Borrower(campaign_id=campaign.id, name="B1", phone_number="+18005550100")
        session.add(borrower)
        await session.flush()

        call = CallRecord(
            campaign_id=campaign.id,
            borrower_id=borrower.id,
            status=CallStatus.INITIATED.value,
            provider_name="mock_a",
            provider_call_id="call_conc_1",
            idempotency_key="key_conc_1",
        )
        session.add(call)
        await session.commit()

    processor = ProviderEventProcessor(session_factory)
    payload = {
        "event_id": "evt_twenty_parallel",
        "provider_call_id": "call_conc_1",
        "event_type": "RINGING",
    }

    # Fan out 20 simultaneous ingest calls
    tasks = [processor.ingest_and_process("mock_a", payload) for _ in range(20)]
    results = await asyncio.gather(*tasks)

    applied_count = sum(1 for r in results if r.applied)
    duplicate_count = sum(1 for r in results if r.status == ProviderEventStatus.DUPLICATE)

    assert applied_count == 1
    assert duplicate_count == 19

    async with session_factory() as session:
        records = (await session.execute(
            select(ProviderEventRecord).where(ProviderEventRecord.provider_event_id == "evt_twenty_parallel")
        )).scalars().all()
        assert len(records) == 1
        assert records[0].status == ProviderEventStatus.PROCESSED.value


@pytest.mark.asyncio
async def test_ten_concurrent_recovery_workers_partition_stale_calls(session_factory):
    """Verify that 10 parallel recovery workers competing for 10 uncertain calls claim each call exactly once without conflicts."""
    now = datetime.now(timezone.utc)
    registry = TelecomProviderRegistry()
    mock_a = MockProviderA(name="mock_a", latency_seconds=0.0)
    registry.register(mock_a, set_as_default=True)

    call_ids = []
    async with session_factory() as session:
        campaign = Campaign(name="Conc_Rec_Camp", status="ACTIVE", dialing_mode="PROGRESSIVE")
        session.add(campaign)
        await session.flush()

        borrower = Borrower(campaign_id=campaign.id, name="B2", phone_number="+18005550101")
        session.add(borrower)
        await session.flush()

        for i in range(10):
            mock_a._calls_by_provider_id[f"call_conc_rec_{i}"] = {"status": ProviderCallStatus.TERMINATED}
            c = CallRecord(
                campaign_id=campaign.id,
                borrower_id=borrower.id,
                status=CallStatus.SUBMISSION_UNKNOWN.value,
                provider_name="mock_a",
                provider_call_id=f"call_conc_rec_{i}",
                idempotency_key=f"key_conc_rec_{i}",
            )
            session.add(c)
            await session.flush()
            call_ids.append(c.id)
        await session.commit()

    # Create 10 distinct recovery workers
    workers = [
        RecoveryService(session_factory, registry, worker_id=f"worker_{i}", recovery_lease_seconds=30.0)
        for i in range(10)
    ]

    # Run all 10 workers in parallel
    results = await asyncio.gather(*(w.run_once(now=now) for w in workers))

    total_reconciled = sum(r.calls_reconciled_terminated for r in results)
    assert total_reconciled == 10

    # Ensure all calls transitioned to terminal state
    async with session_factory() as session:
        calls = (await session.execute(select(CallRecord).where(CallRecord.id.in_(call_ids)))).scalars().all()
        for c in calls:
            assert c.status in [CallStatus.FAILED.value, CallStatus.CANCELLED.value]
