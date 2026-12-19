"""Concurrency tests for OutboxDispatcherService atomic claiming and mutual exclusion."""
import asyncio
from datetime import datetime, timezone
import pytest
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smartdialer.domain.enums import AgentStatus, BorrowerStatus, CallStatus, OutboxStatus
from smartdialer.domain.models import Agent, Borrower, Campaign, CallRecord, OutboxEvent
from smartdialer.application.allocation import CallAllocator
from smartdialer.infrastructure.providers.mock_provider_a import MockProviderA
from smartdialer.infrastructure.providers.registry import TelecomProviderRegistry
from smartdialer.infrastructure.workers.outbox_dispatcher import OutboxDispatcherService


@pytest.mark.asyncio
async def test_two_dispatchers_cannot_claim_same_event_simultaneously(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
):
    """
    Verify that when two concurrent dispatchers attempt to claim the same pending outbox event,
    strictly ONE worker wins the claim and the second worker receives 0 claimed events.
    """
    allocator = CallAllocator(session_factory=session_factory)
    alloc_res = await allocator.allocate(campaign_id=sample_campaign.id)
    assert alloc_res.success is True

    registry = TelecomProviderRegistry()
    registry.register(MockProviderA(name="mock_a", latency_seconds=0.0), set_as_default=True)

    dispatcher_1 = OutboxDispatcherService(
        session_factory=session_factory,
        provider_registry=registry,
        worker_id="worker_alpha",
    )
    dispatcher_2 = OutboxDispatcherService(
        session_factory=session_factory,
        provider_registry=registry,
        worker_id="worker_beta",
    )

    # Compete simultaneously to claim
    claimed_1, claimed_2 = await asyncio.gather(
        dispatcher_1.claim_pending_events(batch_size=1),
        dispatcher_2.claim_pending_events(batch_size=1),
    )

    total_claimed = len(claimed_1) + len(claimed_2)
    assert total_claimed == 1  # Strictly 1 winner

    winner_worker = claimed_1[0] if claimed_1 else claimed_2[0]
    async with session_factory() as session:
        event = await session.get(OutboxEvent, alloc_res.outbox_event_id)
        assert event.status == OutboxStatus.PROCESSING.value
        assert event.locked_by in {"worker_alpha", "worker_beta"}


@pytest.mark.asyncio
async def test_multiple_dispatchers_competing_partition_events_disjointly(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
):
    """
    Seed 10 pending outbox events. Launch 4 concurrent dispatcher workers.
    Verify all 10 events are claimed and processed with ZERO overlap or duplicates.
    """
    # Seed 10 agents, 10 borrowers, 10 calls, 10 outbox events
    event_ids = []
    async with session_factory() as session:
        for i in range(10):
            agent = Agent(
                campaign_id=sample_campaign.id,
                name=f"Agent_{i}",
                status=AgentStatus.RESERVED.value,
                last_heartbeat_at=datetime.now(timezone.utc),
            )
            borrower = Borrower(
                campaign_id=sample_campaign.id,
                name=f"Borrower_{i}",
                phone_number=f"+155500000{i:02d}",
                status=BorrowerStatus.RESERVED.value,
            )
            session.add(agent)
            session.add(borrower)
            await session.flush()

            call = CallRecord(
                campaign_id=sample_campaign.id,
                agent_id=agent.id,
                borrower_id=borrower.id,
                status=CallStatus.RESERVED.value,
                idempotency_key=f"concurrent_test_key_{i}",
                provider_name="mock_a",
            )
            session.add(call)
            await session.flush()

            payload = {
                "call_id": call.id,
                "campaign_id": sample_campaign.id,
                "agent_id": agent.id,
                "borrower_id": borrower.id,
                "phone_number": borrower.phone_number,
                "idempotency_key": call.idempotency_key,
                "provider_name": "mock_a",
            }
            import json
            outbox = OutboxEvent(
                aggregate_type="call",
                aggregate_id=str(call.id),
                event_type="DISPATCH_CALL",
                payload=json.dumps(payload),
                status=OutboxStatus.PENDING.value,
            )
            session.add(outbox)
            await session.flush()
            event_ids.append(outbox.id)

        await session.commit()

    registry = TelecomProviderRegistry()
    registry.register(MockProviderA(name="mock_a", latency_seconds=0.005), set_as_default=True)

    dispatchers = [
        OutboxDispatcherService(
            session_factory=session_factory,
            provider_registry=registry,
            worker_id=f"worker_{w}",
            batch_size=5,
        )
        for w in range(4)
    ]

    # Run dispatchers concurrently until all pending events are processed
    async def run_worker(d):
        results = []
        for _ in range(5):  # loop up to 5 times to consume queue
            batch = await d.process_batch()
            if not batch:
                break
            results.extend(batch)
        return results

    all_results = await asyncio.gather(*(run_worker(d) for d in dispatchers))
    flat_results = [r for sub in all_results for r in sub]

    processed_ids = [r.event_id for r in flat_results if r.success]
    assert len(processed_ids) == 10
    # Strictly unique! Zero duplicate claims across workers
    assert len(set(processed_ids)) == 10

    async with session_factory() as session:
        published_count = (
            await session.execute(
                select(func.count(OutboxEvent.id)).where(OutboxEvent.status == OutboxStatus.PUBLISHED.value)
            )
        ).scalar_one()
        assert published_count == 10

        initiated_count = (
            await session.execute(
                select(func.count(CallRecord.id)).where(CallRecord.status == CallStatus.INITIATED.value)
            )
        ).scalar_one()
        assert initiated_count == 10
