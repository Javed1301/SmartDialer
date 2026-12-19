"""Tests verifying atomic CAS claim invariants, non-premature cancellation, and Zero-Orphan protections."""
from datetime import datetime, timezone, timedelta
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smartdialer.domain.enums import AgentStatus, CallStatus, CancellationOutcome
from smartdialer.domain.models import Agent, Borrower, Campaign, CallRecord
from smartdialer.domain.services.atomic_claim import AtomicBridgeClaimService


@pytest.mark.asyncio
async def test_failed_agent_cas_does_not_immediately_mark_call_cancelled(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_borrower: Borrower,
):
    """
    CRITICAL INVARIANT:
    A call must NEVER enter a terminal cancellation state merely because a cancellation
    request was sent or accepted. When Agent CAS fails, the call CAS to BRIDGING rolls back,
    and the call enters CANCEL_REQUESTED (not CANCELLED).
    """
    claim_service = AtomicBridgeClaimService(session_factory)

    # 1. Setup: Agent is PAUSED (cannot take bridge)
    async with session_factory() as session:
        agent = Agent(
            campaign_id=sample_campaign.id,
            name="Paused Agent",
            status=AgentStatus.PAUSED.value,
            last_heartbeat_at=datetime.now(timezone.utc),
        )
        session.add(agent)
        await session.commit()
        await session.refresh(agent)
        agent_id = agent.id

        # Call is in RINGING bound to this agent
        call = CallRecord(
            campaign_id=sample_campaign.id,
            borrower_id=sample_borrower.id,
            agent_id=agent_id,
            status=CallStatus.RINGING.value,
            idempotency_key="call_cas_paused_agent",
        )
        session.add(call)
        await session.commit()
        await session.refresh(call)
        call_id = call.id

    # 2. Execute Bridge Claim without immediate carrier confirmation
    result = await claim_service.execute_bridge_claim(call_id=call_id, agent_id=agent_id)

    # 3. Assertions
    assert result.success is False
    assert result.status == "CANCEL_REQUESTED"

    # Verify database state
    async with session_factory() as session:
        db_call = await session.get(CallRecord, call_id)
        db_agent = await session.get(Agent, agent_id)

        # Call is in CANCEL_REQUESTED — NOT CANCELLED!
        assert db_call.status == CallStatus.CANCEL_REQUESTED.value
        assert db_call.failure_reason == "SAFETY_ABANDONED_AGENT_UNAVAILABLE_AT_BRIDGE"

        # Agent remained PAUSED
        assert db_agent.status == AgentStatus.PAUSED.value


@pytest.mark.asyncio
async def test_cancellation_accepted_pending_confirmation_keeps_call_protected(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_borrower: Borrower,
):
    """
    HTTP 200/202 carrier acceptance means 'cancel requested', not 'call terminated'.
    The call must remain in CANCEL_REQUESTED and the agent in quarantine.
    Attempting to assign the agent to another active call must fail due to partial unique index.
    """
    claim_service = AtomicBridgeClaimService(session_factory)
    now = datetime.now(timezone.utc)

    async with session_factory() as session:
        agent = Agent(
            campaign_id=sample_campaign.id,
            name="Held Agent",
            status=AgentStatus.DIALING.value,
            last_heartbeat_at=now - timedelta(seconds=60),  # Stale heartbeat
        )
        session.add(agent)
        await session.commit()
        await session.refresh(agent)
        agent_id = agent.id

        call = CallRecord(
            campaign_id=sample_campaign.id,
            borrower_id=sample_borrower.id,
            agent_id=agent_id,
            status=CallStatus.ANSWERED.value,
            provider_call_id="prov_call_101",
            idempotency_key="call_pending_cancel",
        )
        session.add(call)
        await session.commit()
        await session.refresh(call)
        call_id = call.id

        agent.current_call_id = call_id
        await session.commit()

    # Provider returns HTTP 202 accepted (pending confirmation)
    async def mock_provider_cancel(prov_id: str) -> CancellationOutcome:
        return CancellationOutcome.ACCEPTED_PENDING_CONFIRMATION

    result = await claim_service.execute_bridge_claim(
        call_id=call_id,
        agent_id=agent_id,
        now=now,
        cancellation_provider=mock_provider_cancel,
    )

    assert result.status == "CANCEL_REQUESTED"

    async with session_factory() as session:
        db_call = await session.get(CallRecord, call_id)
        db_agent = await session.get(Agent, agent_id)

        # Call is CANCEL_REQUESTED
        assert db_call.status == CallStatus.CANCEL_REQUESTED.value
        # Agent is held in AGENT_OCCUPANCY_UNKNOWN (quarantined)
        assert db_agent.status == AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value

        # Invariant: Active call uniqueness protection remains active!
        # Attempting to assign agent_id to a new active call fails with IntegrityError
        call_conflict = CallRecord(
            campaign_id=sample_campaign.id,
            borrower_id=sample_borrower.id,
            agent_id=agent_id,
            status=CallStatus.RINGING.value,
            idempotency_key="call_conflict_while_cancel_requested",
        )
        session.add(call_conflict)
        with pytest.raises(IntegrityError):
            await session.commit()


@pytest.mark.asyncio
async def test_cancellation_timeout_transitions_to_reconciliation(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_borrower: Borrower,
):
    """
    If carrier cancellation times out or fails with unknown outcome,
    call must transition to RECONCILIATION_REQUIRED, holding agent in quarantine.
    """
    claim_service = AtomicBridgeClaimService(session_factory)
    now = datetime.now(timezone.utc)

    async with session_factory() as session:
        agent = Agent(
            campaign_id=sample_campaign.id,
            name="Recon Agent",
            status=AgentStatus.DIALING.value,
            last_heartbeat_at=now - timedelta(seconds=60),
        )
        session.add(agent)
        await session.commit()
        await session.refresh(agent)
        agent_id = agent.id

        call = CallRecord(
            campaign_id=sample_campaign.id,
            borrower_id=sample_borrower.id,
            agent_id=agent_id,
            status=CallStatus.RINGING.value,
            provider_call_id="prov_call_timeout",
            idempotency_key="call_cancel_timeout",
        )
        session.add(call)
        await session.commit()
        await session.refresh(call)
        call_id = call.id

        agent.current_call_id = call_id
        await session.commit()

    async def mock_timeout_cancel(prov_id: str) -> CancellationOutcome:
        return CancellationOutcome.TIMEOUT

    result = await claim_service.execute_bridge_claim(
        call_id=call_id,
        agent_id=agent_id,
        now=now,
        cancellation_provider=mock_timeout_cancel,
    )

    assert result.status == "RECONCILIATION_REQUIRED"

    async with session_factory() as session:
        db_call = await session.get(CallRecord, call_id)
        db_agent = await session.get(Agent, agent_id)

        assert db_call.status == CallStatus.RECONCILIATION_REQUIRED.value
        assert db_agent.status == AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value

        # Even under RECONCILIATION_REQUIRED, uniqueness index is NOT released
        competing_call = CallRecord(
            campaign_id=sample_campaign.id,
            borrower_id=sample_borrower.id,
            agent_id=agent_id,
            status=CallStatus.RESERVED.value,
            idempotency_key="competing_during_recon",
        )
        session.add(competing_call)
        with pytest.raises(IntegrityError):
            await session.commit()


@pytest.mark.asyncio
async def test_confirmed_provider_termination_permits_cancelled_transition(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_borrower: Borrower,
):
    """
    When provider definitively confirms termination (CONFIRMED_TERMINATED),
    the call transitions to CANCELLED, and the agent is safely freed to AVAILABLE.
    """
    claim_service = AtomicBridgeClaimService(session_factory)
    now = datetime.now(timezone.utc)

    async with session_factory() as session:
        agent = Agent(
            campaign_id=sample_campaign.id,
            name="Freeing Agent",
            status=AgentStatus.DIALING.value,
            last_heartbeat_at=now - timedelta(seconds=60),
        )
        session.add(agent)
        await session.commit()
        await session.refresh(agent)
        agent_id = agent.id

        call = CallRecord(
            campaign_id=sample_campaign.id,
            borrower_id=sample_borrower.id,
            agent_id=agent_id,
            status=CallStatus.ANSWERED.value,
            provider_call_id="prov_confirmed_term",
            idempotency_key="call_confirmed_term",
        )
        session.add(call)
        await session.commit()
        await session.refresh(call)
        call_id = call.id

        agent.current_call_id = call_id
        await session.commit()

    async def mock_confirmed_cancel(prov_id: str) -> CancellationOutcome:
        return CancellationOutcome.CONFIRMED_TERMINATED

    result = await claim_service.execute_bridge_claim(
        call_id=call_id,
        agent_id=agent_id,
        now=now,
        cancellation_provider=mock_confirmed_cancel,
    )

    assert result.status == "SAFETY_ABANDONED_CONFIRMED"

    async with session_factory() as session:
        db_call = await session.get(CallRecord, call_id)
        db_agent = await session.get(Agent, agent_id)

        # Call is now authoritatively CANCELLED
        assert db_call.status == CallStatus.CANCELLED.value
        # Agent is cleanly released
        assert db_agent.status == AgentStatus.AVAILABLE.value
        assert db_agent.current_call_id is None

        # Partial unique index is released: agent can now take a new active call
        new_call = CallRecord(
            campaign_id=sample_campaign.id,
            borrower_id=sample_borrower.id,
            agent_id=agent_id,
            status=CallStatus.RINGING.value,
            idempotency_key="call_after_confirmed_cancel",
        )
        session.add(new_call)
        await session.commit()
        assert new_call.id is not None


@pytest.mark.asyncio
async def test_duplicate_cancellation_confirmation_is_idempotent(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_borrower: Borrower,
):
    """Calling handle_cancellation_confirmation on an already cancelled call is an idempotent no-op."""
    claim_service = AtomicBridgeClaimService(session_factory)

    async with session_factory() as session:
        call = CallRecord(
            campaign_id=sample_campaign.id,
            borrower_id=sample_borrower.id,
            agent_id=None,
            status=CallStatus.CANCEL_REQUESTED.value,
            idempotency_key="call_idempotent_cancel",
        )
        session.add(call)
        await session.commit()
        await session.refresh(call)
        call_id = call.id

    # First confirmation: updates to CANCELLED
    first_res = await claim_service.handle_cancellation_confirmation(call_id=call_id, agent_id=None)
    assert first_res is True

    # Duplicate confirmation: returns False (no rows affected), call remains CANCELLED
    dup_res = await claim_service.handle_cancellation_confirmation(call_id=call_id, agent_id=None)
    assert dup_res is False

    async with session_factory() as session:
        db_call = await session.get(CallRecord, call_id)
        assert db_call.status == CallStatus.CANCELLED.value


@pytest.mark.asyncio
async def test_successful_atomic_bridge_claim(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_borrower: Borrower,
):
    """
    When Agent is DIALING with fresh heartbeat and matches call_id, both Call and Agent
    atomically advance to BRIDGING within the same committed transaction.
    """
    claim_service = AtomicBridgeClaimService(session_factory)
    now = datetime.now(timezone.utc)

    async with session_factory() as session:
        agent = Agent(
            campaign_id=sample_campaign.id,
            name="Ready Agent",
            status=AgentStatus.DIALING.value,
            last_heartbeat_at=now,
        )
        session.add(agent)
        await session.commit()
        await session.refresh(agent)
        agent_id = agent.id

        call = CallRecord(
            campaign_id=sample_campaign.id,
            borrower_id=sample_borrower.id,
            agent_id=agent_id,
            status=CallStatus.ANSWERED.value,
            idempotency_key="call_cas_success",
        )
        session.add(call)
        await session.commit()
        await session.refresh(call)
        call_id = call.id

        agent.current_call_id = call_id
        await session.commit()

    result = await claim_service.execute_bridge_claim(call_id=call_id, agent_id=agent_id, now=now)

    assert result.success is True
    assert result.status == "CLAIM_SUCCEEDED"
    assert result.bridge_idempotency_key is not None

    async with session_factory() as session:
        db_call = await session.get(CallRecord, call_id)
        db_agent = await session.get(Agent, agent_id)

        assert db_call.status == CallStatus.BRIDGING.value
        assert db_call.bridge_idempotency_key == result.bridge_idempotency_key
        assert db_call.bridge_lease_expires_at is not None

        assert db_agent.status == AgentStatus.BRIDGING.value
        assert db_agent.bridge_lease_expires_at is not None
