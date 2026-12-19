"""Unit tests for CallAllocator atomic reservations, CAS, and zero-orphan rollback."""
from datetime import datetime, timezone, timedelta
import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smartdialer.domain.enums import AgentStatus, BorrowerStatus, CallStatus, CampaignStatus
from smartdialer.domain.models import Agent, Borrower, Campaign, CallRecord
from smartdialer.application.allocation import CallAllocator, AllocationResult


@pytest.mark.asyncio
async def test_successful_allocation_and_call_creation(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
):
    """Verify successful atomic reservation of Agent + Borrower and CallRecord creation."""
    allocator = CallAllocator(session_factory, default_lease_seconds=30.0)
    now = datetime.now(timezone.utc)

    result = await allocator.allocate(campaign_id=sample_campaign.id, now=now)

    assert result.success is True
    assert result.call_id is not None
    assert result.agent_id == sample_agent.id
    assert result.borrower_id == sample_borrower.id
    assert result.reserved_until is not None
    assert result.idempotency_key.startswith(f"call_{sample_campaign.id}_{sample_borrower.id}_")

    # Verify DB state
    async with session_factory() as session:
        agent = await session.get(Agent, sample_agent.id)
        assert agent.status == AgentStatus.RESERVED.value
        assert agent.current_call_id == result.call_id
        assert agent.reserved_until is not None

        borrower = await session.get(Borrower, sample_borrower.id)
        assert borrower.status == BorrowerStatus.RESERVED.value
        assert borrower.reserved_until is not None

        call = await session.get(CallRecord, result.call_id)
        assert call.status == CallStatus.RESERVED.value
        assert call.agent_id == sample_agent.id
        assert call.borrower_id == sample_borrower.id


@pytest.mark.asyncio
async def test_agent_cas_failure_rolls_back_safely(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
):
    """
    If Agent status changes (e.g. PAUSED/OFFLINE) before CAS update,
    Agent CAS fails (0 rows affected) -> transaction rolls back cleanly.
    Borrower remains PENDING; no call created.
    """
    allocator = CallAllocator(session_factory)

    # Change agent to PAUSED
    async with session_factory() as session:
        await session.execute(
            update(Agent)
            .where(Agent.id == sample_agent.id)
            .values(status=AgentStatus.PAUSED.value)
        )
        await session.commit()

    result = await allocator.allocate(
        campaign_id=sample_campaign.id,
        agent_id=sample_agent.id,
    )

    assert result.success is False
    assert result.failure_reason == "AGENT_CAS_FAILED"

    # Verify Borrower remains PENDING and no CallRecord exists
    async with session_factory() as session:
        borrower = await session.get(Borrower, sample_borrower.id)
        assert borrower.status == BorrowerStatus.PENDING.value

        calls = (await session.execute(select(CallRecord))).scalars().all()
        assert len(calls) == 0


@pytest.mark.asyncio
async def test_agent_stale_heartbeat_rejects_allocation(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
):
    """Agent with heartbeat older than 45s cannot be allocated."""
    allocator = CallAllocator(session_factory, default_heartbeat_window_seconds=45.0)
    now = datetime.now(timezone.utc)
    stale_time = now - timedelta(seconds=60)

    async with session_factory() as session:
        await session.execute(
            update(Agent)
            .where(Agent.id == sample_agent.id)
            .values(last_heartbeat_at=stale_time)
        )
        await session.commit()

    result = await allocator.allocate(campaign_id=sample_campaign.id, now=now)

    assert result.success is False
    assert result.failure_reason in {"NO_AVAILABLE_AGENTS", "AGENT_CAS_FAILED"}

    # Borrower untouched
    async with session_factory() as session:
        borrower = await session.get(Borrower, sample_borrower.id)
        assert borrower.status == BorrowerStatus.PENDING.value


@pytest.mark.asyncio
async def test_borrower_cas_failure_rolls_back_agent(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
):
    """
    CRITICAL ATOMIC INVARIANT:
    If Borrower CAS fails (e.g. borrower was already reserved by another thread),
    the entire transaction MUST roll back.
    The Agent MUST NOT remain in RESERVED state; must revert to AVAILABLE.
    No partial reservation leak.
    """
    allocator = CallAllocator(session_factory)

    # Change borrower to CONNECTED (not PENDING)
    async with session_factory() as session:
        await session.execute(
            update(Borrower)
            .where(Borrower.id == sample_borrower.id)
            .values(status=BorrowerStatus.CONNECTED.value)
        )
        await session.commit()

    result = await allocator.allocate(
        campaign_id=sample_campaign.id,
        agent_id=sample_agent.id,
        borrower_id=sample_borrower.id,
    )

    assert result.success is False
    assert result.failure_reason == "BORROWER_CAS_FAILED"

    # Verify Agent rolled back to AVAILABLE
    async with session_factory() as session:
        agent = await session.get(Agent, sample_agent.id)
        assert agent.status == AgentStatus.AVAILABLE.value
        assert agent.current_call_id is None
        assert agent.reserved_until is None

        calls = (await session.execute(select(CallRecord))).scalars().all()
        assert len(calls) == 0


@pytest.mark.asyncio
async def test_call_creation_failure_rolls_back_all_reservations(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
):
    """
    If CallRecord creation fails (e.g. duplicate idempotency key violates unique index),
    the entire transaction rolls back.
    Agent remains AVAILABLE, Borrower remains PENDING, no CallRecord created.
    """
    allocator = CallAllocator(session_factory)
    collision_key = "duplicate_fixed_idempotency_key"

    # Pre-insert a call with collision_key
    async with session_factory() as session:
        pre_call = CallRecord(
            campaign_id=sample_campaign.id,
            borrower_id=sample_borrower.id,
            agent_id=None,
            status=CallStatus.QUEUED.value,
            idempotency_key=collision_key,
        )
        session.add(pre_call)
        await session.commit()

    # Attempt allocation with same idempotency key
    result = await allocator.allocate(
        campaign_id=sample_campaign.id,
        agent_id=sample_agent.id,
        borrower_id=sample_borrower.id,
        idempotency_key=collision_key,
    )

    assert result.success is False
    assert result.failure_reason == "INTEGRITY_VIOLATION"

    # Assert Agent was NOT left in RESERVED; rolled back to AVAILABLE
    async with session_factory() as session:
        agent = await session.get(Agent, sample_agent.id)
        assert agent.status == AgentStatus.AVAILABLE.value
        assert agent.current_call_id is None

        # Borrower was NOT left in RESERVED; remains PENDING
        borrower = await session.get(Borrower, sample_borrower.id)
        assert borrower.status == BorrowerStatus.PENDING.value


@pytest.mark.asyncio
async def test_deterministic_borrower_prioritization(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
):
    """
    Borrower selection must deterministically pick:
    ORDER BY attempt_count ASC, last_attempt_at ASC NULLS FIRST, id ASC
    """
    now = datetime.now(timezone.utc)
    allocator = CallAllocator(session_factory)

    async with session_factory() as session:
        # Borrower 1: attempt_count=1, last_attempt_at=now - 2 hours
        b1 = Borrower(
            campaign_id=sample_campaign.id,
            name="Borrower 1",
            phone_number="+1001",
            status=BorrowerStatus.PENDING.value,
            attempt_count=1,
            last_attempt_at=now - timedelta(hours=2),
        )
        # Borrower 2: attempt_count=0 (should be chosen first!)
        b2 = Borrower(
            campaign_id=sample_campaign.id,
            name="Borrower 2",
            phone_number="+1002",
            status=BorrowerStatus.PENDING.value,
            attempt_count=0,
            last_attempt_at=None,
        )
        # Borrower 3: attempt_count=1, last_attempt_at=now - 3 hours
        b3 = Borrower(
            campaign_id=sample_campaign.id,
            name="Borrower 3",
            phone_number="+1003",
            status=BorrowerStatus.PENDING.value,
            attempt_count=1,
            last_attempt_at=now - timedelta(hours=3),
        )
        session.add_all([b1, b2, b3])
        await session.commit()
        b2_id = b2.id

    result = await allocator.allocate(campaign_id=sample_campaign.id, now=now)
    assert result.success is True
    assert result.borrower_id == b2_id  # lowest attempt_count wins!


@pytest.mark.asyncio
async def test_campaign_paused_or_inactive_blocks_allocation(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
):
    """Allocations are rejected if campaign is PAUSED or COMPLETED."""
    allocator = CallAllocator(session_factory)

    async with session_factory() as session:
        await session.execute(
            update(Campaign)
            .where(Campaign.id == sample_campaign.id)
            .values(status=CampaignStatus.PAUSED.value)
        )
        await session.commit()

    result = await allocator.allocate(campaign_id=sample_campaign.id)
    assert result.success is False
    assert result.failure_reason == "CAMPAIGN_NOT_ACTIVE"


@pytest.mark.asyncio
async def test_max_concurrent_calls_limit_blocks_allocation(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
):
    """Allocations are rejected if active call count reaches campaign.max_concurrent_calls."""
    allocator = CallAllocator(session_factory)

    async with session_factory() as session:
        # Set max_concurrent_calls = 1
        await session.execute(
            update(Campaign)
            .where(Campaign.id == sample_campaign.id)
            .values(max_concurrent_calls=1)
        )
        # Create an existing active call
        existing_call = CallRecord(
            campaign_id=sample_campaign.id,
            borrower_id=sample_borrower.id,
            agent_id=None,
            status=CallStatus.INITIATED.value,
            idempotency_key="existing_active_call",
        )
        session.add(existing_call)
        await session.commit()

    result = await allocator.allocate(campaign_id=sample_campaign.id)
    assert result.success is False
    assert result.failure_reason == "MAX_CONCURRENT_CALLS_EXCEEDED"
