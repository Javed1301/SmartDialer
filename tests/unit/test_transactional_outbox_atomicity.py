"""Unit tests verifying atomic commitment of CallAllocation and OutboxEvent."""
import asyncio
from datetime import datetime, timezone
import json
import pytest
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smartdialer.domain.enums import AgentStatus, BorrowerStatus, CallStatus, OutboxStatus
from smartdialer.domain.models import Agent, Borrower, Campaign, CallRecord, OutboxEvent
from smartdialer.application.allocation import CallAllocator


@pytest.mark.asyncio
async def test_allocation_and_outbox_commit_atomically(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
):
    """Verify that a successful allocation persists Agent, Borrower, Call, and OutboxEvent atomically."""
    allocator = CallAllocator(session_factory=session_factory)

    result = await allocator.allocate(campaign_id=sample_campaign.id)
    assert result.success is True
    assert result.call_id is not None
    assert result.outbox_event_id is not None

    async with session_factory() as session:
        # Verify call record exists
        call = await session.get(CallRecord, result.call_id)
        assert call is not None
        assert call.status == CallStatus.RESERVED.value
        assert call.idempotency_key == result.idempotency_key

        # Verify corresponding outbox event exists
        outbox = await session.get(OutboxEvent, result.outbox_event_id)
        assert outbox is not None
        assert outbox.status == OutboxStatus.PENDING.value
        assert outbox.aggregate_type == "call"
        assert outbox.aggregate_id == str(call.id)
        assert outbox.event_type == "DISPATCH_CALL"

        payload = json.loads(outbox.payload)
        assert payload["call_id"] == call.id
        assert payload["campaign_id"] == sample_campaign.id
        assert payload["agent_id"] == sample_agent.id
        assert payload["borrower_id"] == sample_borrower.id
        assert payload["idempotency_key"] == result.idempotency_key


@pytest.mark.asyncio
async def test_allocation_failure_rolls_back_outbox_event(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
):
    """Verify that when allocation fails (e.g. no eligible borrowers), no outbox event is created."""
    allocator = CallAllocator(session_factory=session_factory)

    # Note: No borrower is seeded
    result = await allocator.allocate(campaign_id=sample_campaign.id)
    assert result.success is False
    assert result.failure_reason == "NO_ELIGIBLE_BORROWERS"

    async with session_factory() as session:
        # Verify 0 outbox events and 0 calls exist
        outbox_count = (await session.execute(select(func.count(OutboxEvent.id)))).scalar_one()
        call_count = (await session.execute(select(func.count(CallRecord.id)))).scalar_one()
        assert outbox_count == 0
        assert call_count == 0

        # Verify agent was not reserved
        agent = await session.get(Agent, sample_agent.id)
        assert agent.status == AgentStatus.AVAILABLE.value


@pytest.mark.asyncio
async def test_no_call_can_commit_without_outbox_event(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
    monkeypatch,
):
    """
    Adversarial verification: If outbox event insertion fails (e.g. simulation of DB error),
    the entire transaction rolls back and neither CallRecord nor reservations commit.
    """
    allocator = CallAllocator(session_factory=session_factory)

    # Monkeypatch OutboxEvent constructor or session.add to simulate failure when creating outbox event
    original_add = AsyncSession.add

    def failing_add(self, instance, *args, **kwargs):
        if isinstance(instance, OutboxEvent):
            raise RuntimeError("Simulated transient DB error during OutboxEvent creation")
        return original_add(self, instance, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "add", failing_add)

    result = await allocator.allocate(campaign_id=sample_campaign.id)
    assert result.success is False
    assert result.failure_reason == "ALLOCATION_ERROR"
    assert "Simulated transient DB error" in (result.error_message or "")

    # Invariant check: CallRecord, OutboxEvent, and reservations MUST NOT be persisted
    async with session_factory() as session:
        call_count = (await session.execute(select(func.count(CallRecord.id)))).scalar_one()
        outbox_count = (await session.execute(select(func.count(OutboxEvent.id)))).scalar_one()
        assert call_count == 0
        assert outbox_count == 0

        agent = await session.get(Agent, sample_agent.id)
        assert agent.status == AgentStatus.AVAILABLE.value

        borrower = await session.get(Borrower, sample_borrower.id)
        assert borrower.status == BorrowerStatus.PENDING.value
