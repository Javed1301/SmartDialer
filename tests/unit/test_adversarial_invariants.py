"""Adversarial verification unit tests covering all 5 core invariant areas."""
from datetime import datetime, timezone, timedelta
import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smartdialer.domain.enums import (
    AgentStatus,
    BorrowerStatus,
    CallStatus,
    CampaignStatus,
    CancellationOutcome,
    ACTIVE_CALL_STATUSES,
)
from smartdialer.domain.models import Agent, Borrower, Campaign, CallRecord
from smartdialer.domain.exceptions import InvalidStateTransitionError
from smartdialer.domain.state_machines.call_fsm import CallStateMachine
from smartdialer.domain.services.atomic_claim import AtomicBridgeClaimService
from smartdialer.application.allocation import CallAllocator


# ==============================================================================
# AREA 4: Borrower Eligibility & NULL Cooldown Semantics
# ==============================================================================

@pytest.mark.asyncio
async def test_borrower_with_null_cooldown_is_immediately_eligible(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
):
    """
    Area 4: Verify that cooldown_until IS NULL strictly means 'no cooldown active'.
    Borrowers with NULL cooldown are eligible when attempt_count < max_attempts.
    """
    allocator = CallAllocator(session_factory)
    now = datetime.now(timezone.utc)

    async with session_factory() as session:
        borrower = Borrower(
            campaign_id=sample_campaign.id,
            name="Null Cooldown Debtor",
            phone_number="+15550000",
            status=BorrowerStatus.PENDING.value,
            attempt_count=0,
            cooldown_until=None,  # Explicit NULL
        )
        session.add(borrower)
        await session.commit()
        await session.refresh(borrower)
        b_id = borrower.id

    result = await allocator.allocate(campaign_id=sample_campaign.id, now=now)
    assert result.success is True
    assert result.borrower_id == b_id


@pytest.mark.asyncio
async def test_borrower_with_active_future_cooldown_is_ineligible(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
):
    """
    Area 4 Negative Test: Borrower with active future cooldown cannot be allocated.
    """
    allocator = CallAllocator(session_factory)
    now = datetime.now(timezone.utc)

    async with session_factory() as session:
        borrower = Borrower(
            campaign_id=sample_campaign.id,
            name="Active Cooldown Debtor",
            phone_number="+15550001",
            status=BorrowerStatus.PENDING.value,
            attempt_count=1,
            cooldown_until=now + timedelta(minutes=30),  # Active cooldown
        )
        session.add(borrower)
        await session.commit()

    result = await allocator.allocate(campaign_id=sample_campaign.id, now=now)
    assert result.success is False
    assert result.failure_reason == "NO_ELIGIBLE_BORROWERS"


# ==============================================================================
# AREA 2: Lease Reclamation & Provider Uncertainty Negative Safety Matrix
# ==============================================================================

UNCERTAIN_AND_POST_DISPATCH_STATUSES = [
    CallStatus.INITIATED.value,
    CallStatus.RINGING.value,
    CallStatus.ANSWERED.value,
    CallStatus.BRIDGING.value,
    CallStatus.CONNECTED.value,
    CallStatus.SUBMISSION_UNKNOWN.value,
    CallStatus.CANCEL_REQUESTED.value,
    CallStatus.RECONCILIATION_REQUIRED.value,
    CallStatus.RECONCILIATION_ESCALATED.value,
]


@pytest.mark.parametrize("call_status", UNCERTAIN_AND_POST_DISPATCH_STATUSES)
@pytest.mark.asyncio
async def test_lease_expiry_never_reclaims_post_dispatch_or_uncertain_calls(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    call_status: str,
):
    """
    Area 2: For every post-dispatch or uncertain state:
    1. Call is NOT cancelled by lease sweep.
    2. Agent is NOT released to AVAILABLE (quarantined or active).
    3. Borrower is NOT released to PENDING (quarantined or active).
    4. Active-call uniqueness is preserved.
    """
    allocator = CallAllocator(session_factory, default_lease_seconds=10.0)
    t0 = datetime.now(timezone.utc)
    t_expired = t0 - timedelta(seconds=60)  # Already expired in the past

    async with session_factory() as session:
        agent = Agent(
            campaign_id=sample_campaign.id,
            name=f"Agent for {call_status}",
            status=AgentStatus.RESERVED.value,
            last_heartbeat_at=t0,
            reserved_until=t_expired,
        )
        borrower = Borrower(
            campaign_id=sample_campaign.id,
            name=f"Borrower for {call_status}",
            phone_number="+15559999",
            status=BorrowerStatus.RESERVED.value,
            reserved_until=t_expired,
        )
        session.add_all([agent, borrower])
        await session.commit()
        await session.refresh(agent)
        await session.refresh(borrower)
        a_id = agent.id
        b_id = borrower.id

        call = CallRecord(
            campaign_id=sample_campaign.id,
            borrower_id=b_id,
            agent_id=a_id,
            status=call_status,
            dispatched_at=t0 - timedelta(seconds=70),
            idempotency_key=f"key_{call_status}",
        )
        session.add(call)
        await session.commit()
        await session.refresh(call)
        c_id = call.id

        agent.current_call_id = c_id
        await session.commit()

    # Trigger reclamation sweep at current time
    sweep_res = await allocator.reclaim_expired_leases(now=t0)

    # 1. Assert call was NOT cancelled
    assert sweep_res.reclaimed_calls_count == 0
    async with session_factory() as session:
        db_call = await session.get(CallRecord, c_id)
        assert db_call.status == call_status
        assert db_call.status != CallStatus.CANCELLED.value

        # 2. Assert agent was NOT released to AVAILABLE
        db_agent = await session.get(Agent, a_id)
        assert db_agent.status != AgentStatus.AVAILABLE.value
        # For uncertain calls, agent must be quarantined in AGENT_OCCUPANCY_UNKNOWN
        if call_status in {
            CallStatus.SUBMISSION_UNKNOWN.value,
            CallStatus.CANCEL_REQUESTED.value,
            CallStatus.RECONCILIATION_REQUIRED.value,
            CallStatus.RECONCILIATION_ESCALATED.value,
        }:
            assert db_agent.status == AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value

        # 3. Assert borrower was NOT released to PENDING
        db_borrower = await session.get(Borrower, b_id)
        assert db_borrower.status != BorrowerStatus.PENDING.value
        if call_status in {
            CallStatus.SUBMISSION_UNKNOWN.value,
            CallStatus.RECONCILIATION_REQUIRED.value,
            CallStatus.RECONCILIATION_ESCALATED.value,
        }:
            assert db_borrower.status == BorrowerStatus.UNDER_RECONCILIATION.value

        # 4. Assert active-call partial unique index still strictly blocks agent re-use
        conflicting_call = CallRecord(
            campaign_id=sample_campaign.id,
            borrower_id=b_id,
            agent_id=a_id,
            status=CallStatus.RINGING.value,
            idempotency_key=f"conflict_during_{call_status}",
        )
        session.add(conflicting_call)
        with pytest.raises(IntegrityError):
            await session.commit()


# ==============================================================================
# AREA 3: Milestone 1 Cancellation-Authority Invariant
# ==============================================================================

def test_direct_transition_from_answered_or_ringing_to_cancelled_is_prohibited():
    """
    Area 3: Domain FSM Invariant:
    Neither ANSWERED nor RINGING nor INITIATED can transition directly to CANCELLED.
    Must enter CANCEL_REQUESTED first.
    """
    assert CallStateMachine.can_transition(CallStatus.ANSWERED, CallStatus.CANCELLED) is False
    assert CallStateMachine.can_transition(CallStatus.RINGING, CallStatus.CANCELLED) is False
    assert CallStateMachine.can_transition(CallStatus.INITIATED, CallStatus.CANCELLED) is False

    assert CallStateMachine.can_transition(CallStatus.ANSWERED, CallStatus.CANCEL_REQUESTED) is True
    assert CallStateMachine.can_transition(CallStatus.CANCEL_REQUESTED, CallStatus.CANCELLED) is True
    assert CallStateMachine.can_transition(CallStatus.CANCEL_REQUESTED, CallStatus.RECONCILIATION_REQUIRED) is True
    assert CallStateMachine.can_transition(CallStatus.RECONCILIATION_REQUIRED, CallStatus.CANCELLED) is True


@pytest.mark.asyncio
async def test_cancellation_http_200_alone_cannot_authorize_cancelled_state(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_borrower: Borrower,
):
    """
    Area 3: An HTTP 200/202 from the carrier indicates 'cancellation request accepted',
    NOT 'call termination confirmed'.
    Call MUST remain in CANCEL_REQUESTED and agent quarantined in AGENT_OCCUPANCY_UNKNOWN.
    """
    claim_service = AtomicBridgeClaimService(session_factory)
    now = datetime.now(timezone.utc)

    async with session_factory() as session:
        agent = Agent(
            campaign_id=sample_campaign.id,
            name="Agent 202",
            status=AgentStatus.DIALING.value,
            last_heartbeat_at=now - timedelta(seconds=60),  # Ineligible at bridge
        )
        session.add(agent)
        await session.commit()
        await session.refresh(agent)
        a_id = agent.id

        call = CallRecord(
            campaign_id=sample_campaign.id,
            borrower_id=sample_borrower.id,
            agent_id=a_id,
            status=CallStatus.ANSWERED.value,
            idempotency_key="call_202_accepted",
        )
        session.add(call)
        await session.commit()
        await session.refresh(call)
        c_id = call.id
        agent.current_call_id = c_id
        await session.commit()

    # Provider HTTP 202: ACCEPTED_PENDING_CONFIRMATION
    async def mock_202_provider(prov_id: str) -> CancellationOutcome:
        return CancellationOutcome.ACCEPTED_PENDING_CONFIRMATION

    result = await claim_service.execute_bridge_claim(
        call_id=c_id,
        agent_id=a_id,
        now=now,
        cancellation_provider=mock_202_provider,
    )

    assert result.success is False
    assert result.status == "CANCEL_REQUESTED"

    async with session_factory() as session:
        db_call = await session.get(CallRecord, c_id)
        db_agent = await session.get(Agent, a_id)

        # Invariant: Call is CANCEL_REQUESTED, NOT CANCELLED
        assert db_call.status == CallStatus.CANCEL_REQUESTED.value
        assert db_call.status != CallStatus.CANCELLED.value

        # Invariant: Agent is quarantined, NOT AVAILABLE
        assert db_agent.status == AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value
        assert db_agent.status != AgentStatus.AVAILABLE.value


@pytest.mark.asyncio
async def test_duplicate_authoritative_termination_confirmations_are_idempotent(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_borrower: Borrower,
):
    """
    Area 3: Duplicate authoritative carrier termination confirmations are idempotent.
    The first transitions to CANCELLED and releases agent.
    The second returns False without error.
    """
    claim_service = AtomicBridgeClaimService(session_factory)
    now = datetime.now(timezone.utc)

    async with session_factory() as session:
        agent = Agent(
            campaign_id=sample_campaign.id,
            name="Idempotent Agent",
            status=AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value,
            last_heartbeat_at=now,
        )
        session.add(agent)
        await session.commit()
        await session.refresh(agent)
        a_id = agent.id

        call = CallRecord(
            campaign_id=sample_campaign.id,
            borrower_id=sample_borrower.id,
            agent_id=a_id,
            status=CallStatus.CANCEL_REQUESTED.value,
            idempotency_key="call_idempotent_cancel",
        )
        session.add(call)
        await session.commit()
        await session.refresh(call)
        c_id = call.id
        agent.current_call_id = c_id
        await session.commit()

    # First authoritative termination confirmation
    first_res = await claim_service.handle_cancellation_confirmation(call_id=c_id, agent_id=a_id)
    assert first_res is True

    async with session_factory() as session:
        db_call = await session.get(CallRecord, c_id)
        db_agent = await session.get(Agent, a_id)
        assert db_call.status == CallStatus.CANCELLED.value
        assert db_agent.status == AgentStatus.AVAILABLE.value

    # Second (duplicate) authoritative termination confirmation
    second_res = await claim_service.handle_cancellation_confirmation(call_id=c_id, agent_id=a_id)
    assert second_res is False  # Safely ignored, already terminal
