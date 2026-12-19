"""Unit tests for reservation lease expiration, reclamation sweeps, and renewal safety."""
from datetime import datetime, timezone, timedelta
import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smartdialer.domain.enums import AgentStatus, BorrowerStatus, CallStatus
from smartdialer.domain.models import Agent, Borrower, Campaign, CallRecord
from smartdialer.application.allocation import CallAllocator


@pytest.mark.asyncio
async def test_successful_reservation_records_explicit_lease_expiry(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
):
    """Criterion 5: Every successful reservation receives an explicit expiration timestamp."""
    allocator = CallAllocator(session_factory, default_lease_seconds=30.0)
    start_time = datetime.now(timezone.utc)

    result = await allocator.allocate(campaign_id=sample_campaign.id, now=start_time)
    assert result.success is True
    assert result.reserved_until is not None
    assert result.reserved_until == start_time + timedelta(seconds=30.0)

    async with session_factory() as session:
        agent = await session.get(Agent, sample_agent.id)
        # Normalize timezone for SQLite compatibility
        agent_expiry = agent.reserved_until if agent.reserved_until.tzinfo else agent.reserved_until.replace(tzinfo=timezone.utc)
        assert agent_expiry == result.reserved_until

        borrower = await session.get(Borrower, sample_borrower.id)
        borrower_expiry = borrower.reserved_until if borrower.reserved_until.tzinfo else borrower.reserved_until.replace(tzinfo=timezone.utc)
        assert borrower_expiry == result.reserved_until


@pytest.mark.asyncio
async def test_expired_lease_eligible_for_safe_reclamation(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
):
    """
    Criterion 5 & 7C: Expired pre-dispatch reservation becomes eligible for safe reclamation.
    When lease expires without dispatch:
    - Call -> CANCELLED (RESERVATION_LEASE_EXPIRED)
    - Agent -> AVAILABLE (current_call_id=None, reserved_until=None)
    - Borrower -> PENDING (reserved_until=None)
    """
    allocator = CallAllocator(session_factory, default_lease_seconds=30.0)
    t0 = datetime.now(timezone.utc)

    alloc_res = await allocator.allocate(campaign_id=sample_campaign.id, now=t0)
    assert alloc_res.success is True

    # Fast forward time to T0 + 35 seconds (lease expired)
    t_sweep = t0 + timedelta(seconds=35)
    reclaim_res = await allocator.reclaim_expired_leases(now=t_sweep)

    assert reclaim_res.reclaimed_calls_count == 1
    assert reclaim_res.reclaimed_agents_count == 1
    assert reclaim_res.reclaimed_borrowers_count == 1

    # Verify DB state
    async with session_factory() as session:
        call = await session.get(CallRecord, alloc_res.call_id)
        assert call.status == CallStatus.CANCELLED.value
        assert call.failure_reason == "RESERVATION_LEASE_EXPIRED"

        agent = await session.get(Agent, sample_agent.id)
        assert agent.status == AgentStatus.AVAILABLE.value
        assert agent.current_call_id is None
        assert agent.reserved_until is None

        borrower = await session.get(Borrower, sample_borrower.id)
        assert borrower.status == BorrowerStatus.PENDING.value
        assert borrower.reserved_until is None


@pytest.mark.asyncio
async def test_unexpired_lease_cannot_be_reclaimed(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
):
    """Criterion 7C: Unexpired reservation lease CANNOT be reclaimed."""
    allocator = CallAllocator(session_factory, default_lease_seconds=30.0)
    t0 = datetime.now(timezone.utc)

    alloc_res = await allocator.allocate(campaign_id=sample_campaign.id, now=t0)
    assert alloc_res.success is True

    # Sweep at T0 + 10s (lease is still active for another 20s)
    t_early = t0 + timedelta(seconds=10)
    reclaim_res = await allocator.reclaim_expired_leases(now=t_early)

    assert reclaim_res.reclaimed_calls_count == 0
    assert reclaim_res.reclaimed_agents_count == 0
    assert reclaim_res.reclaimed_borrowers_count == 0

    # Resources remain locked in RESERVED
    async with session_factory() as session:
        agent = await session.get(Agent, sample_agent.id)
        assert agent.status == AgentStatus.RESERVED.value

        borrower = await session.get(Borrower, sample_borrower.id)
        assert borrower.status == BorrowerStatus.RESERVED.value

        call = await session.get(CallRecord, alloc_res.call_id)
        assert call.status == CallStatus.RESERVED.value


@pytest.mark.asyncio
async def test_stale_reservation_owner_cannot_release_newer_reservation(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
):
    """
    Criterion 5 & 7C: Stale reservation owner cannot release a newer reservation.
    Worker 1 allocates Call 1. Lease expires and is reclaimed.
    Worker 2 allocates Call 2 with the same Agent.
    Worker 1 attempts to release Agent for Call 1 -> Rejected (returns False).
    Agent remains bound to Call 2.
    """
    allocator = CallAllocator(session_factory, default_lease_seconds=10.0)
    t0 = datetime.now(timezone.utc)

    # 1. Worker 1 allocates Call 1
    res1 = await allocator.allocate(campaign_id=sample_campaign.id, now=t0)
    assert res1.success is True
    call1_id = res1.call_id

    # 2. Lease expires and is reclaimed
    t_reclaim = t0 + timedelta(seconds=15)
    await allocator.reclaim_expired_leases(now=t_reclaim)

    # 3. Create second borrower and allocate Call 2 to same agent
    async with session_factory() as session:
        b2 = Borrower(
            campaign_id=sample_campaign.id,
            name="Borrower 2",
            phone_number="+1888",
            status=BorrowerStatus.PENDING.value,
        )
        session.add(b2)
        await session.commit()
        await session.refresh(b2)
        b2_id = b2.id

    t_alloc2 = t_reclaim + timedelta(seconds=1)
    res2 = await allocator.allocate(
        campaign_id=sample_campaign.id,
        agent_id=sample_agent.id,
        borrower_id=b2_id,
        now=t_alloc2,
    )
    assert res2.success is True
    call2_id = res2.call_id

    # 4. Stale Worker 1 attempts to release reservation for Call 1
    stale_release_ok = await allocator.release_reservation(
        call_id=call1_id,
        agent_id=sample_agent.id,
        borrower_id=sample_borrower.id,
    )
    assert stale_release_ok is False

    # 5. Verify Agent remains RESERVED for Call 2
    async with session_factory() as session:
        agent = await session.get(Agent, sample_agent.id)
        assert agent.status == AgentStatus.RESERVED.value
        assert agent.current_call_id == call2_id


@pytest.mark.asyncio
async def test_stale_reservation_owner_cannot_renew_lease(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
):
    """Stale worker cannot renew an already expired or reassigned lease."""
    allocator = CallAllocator(session_factory, default_lease_seconds=10.0)
    t0 = datetime.now(timezone.utc)

    res = await allocator.allocate(campaign_id=sample_campaign.id, now=t0)
    assert res.success is True

    # Reclaim expired lease
    t_expired = t0 + timedelta(seconds=15)
    await allocator.reclaim_expired_leases(now=t_expired)

    # Stale worker attempts renewal of reclaimed lease
    renew_ok = await allocator.renew_lease(
        call_id=res.call_id,
        agent_id=sample_agent.id,
        borrower_id=sample_borrower.id,
        extension_seconds=30.0,
        now=t_expired,
    )
    assert renew_ok is False


@pytest.mark.asyncio
async def test_lease_expiry_cannot_release_agent_with_uncertain_active_call(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
):
    """
    CRITICAL DISTRIBUTED SAFETY INVARIANT (Criterion 5 & 7C):
    If a call was dispatched and has an uncertain outcome (e.g. SUBMISSION_UNKNOWN,
    RECONCILIATION_REQUIRED, RECONCILIATION_ESCALATED, CANCEL_REQUESTED),
    reservation lease expiry MUST NEVER silently release the agent to AVAILABLE.
    The agent MUST be quarantined in AGENT_OCCUPANCY_UNKNOWN to prevent double-occupancy.
    """
    allocator = CallAllocator(session_factory, default_lease_seconds=10.0)
    t0 = datetime.now(timezone.utc)

    res = await allocator.allocate(campaign_id=sample_campaign.id, now=t0)
    assert res.success is True

    # Simulate that call was dispatched to carrier, but timed out into SUBMISSION_UNKNOWN
    async with session_factory() as session:
        await session.execute(
            update(CallRecord)
            .where(CallRecord.id == res.call_id)
            .values(
                status=CallStatus.SUBMISSION_UNKNOWN.value,
                dispatched_at=t0 + timedelta(seconds=1),
            )
        )
        await session.commit()

    # Fast forward past lease expiry and trigger reclamation sweep
    t_sweep = t0 + timedelta(seconds=20)
    sweep_res = await allocator.reclaim_expired_leases(now=t_sweep)

    # Assert agent was NOT released to AVAILABLE; instead quarantined!
    assert sweep_res.quarantined_agents_count == 1
    assert sweep_res.reclaimed_agents_count == 0

    async with session_factory() as session:
        agent = await session.get(Agent, sample_agent.id)
        assert agent.status == AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value
        assert agent.status != AgentStatus.AVAILABLE.value
