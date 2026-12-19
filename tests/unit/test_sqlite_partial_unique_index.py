"""Executable SQLite tests proving the active-call-per-agent partial unique index invariants."""
import pytest
from sqlalchemy import update, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from smartdialer.domain.enums import CallStatus
from smartdialer.domain.models import Agent, Borrower, Campaign, CallRecord


@pytest.mark.asyncio
async def test_duplicate_active_agent_assignment_is_rejected(
    db_session: AsyncSession,
    sample_campaign: Campaign,
    sample_borrower: Borrower,
    sample_agent: Agent,
):
    """
    Criterion 5.1: Duplicate active agent assignments are rejected.
    Attempting to insert a second active call for the same agent raises IntegrityError.
    """
    campaign_id = sample_campaign.id
    borrower_id = sample_borrower.id
    agent_id = sample_agent.id

    # Call 1: Active with sample_agent
    call1 = CallRecord(
        campaign_id=campaign_id,
        borrower_id=borrower_id,
        agent_id=agent_id,
        status=CallStatus.RINGING.value,
        idempotency_key="call_active_1",
    )
    db_session.add(call1)
    await db_session.commit()

    # Call 2: Second active call attempting to bind to the SAME agent
    call2 = CallRecord(
        campaign_id=campaign_id,
        borrower_id=borrower_id,
        agent_id=agent_id,
        status=CallStatus.BRIDGING.value,
        idempotency_key="call_active_2",
    )
    db_session.add(call2)

    with pytest.raises(IntegrityError):
        await db_session.commit()

    await db_session.rollback()


@pytest.mark.asyncio
async def test_terminal_calls_release_active_agent_uniqueness_constraint(
    db_session: AsyncSession,
    sample_campaign: Campaign,
    sample_borrower: Borrower,
    sample_agent: Agent,
):
    """
    Criterion 5.2: Terminal calls release the active-agent uniqueness constraint.
    Once a call transitions to COMPLETED, FAILED, or CANCELLED, the agent is freed
    in the partial unique index, allowing a new active call to bind.
    """
    campaign_id = sample_campaign.id
    borrower_id = sample_borrower.id
    agent_id = sample_agent.id

    # 1. Active Call 1 (CONNECTED)
    call1 = CallRecord(
        campaign_id=campaign_id,
        borrower_id=borrower_id,
        agent_id=agent_id,
        status=CallStatus.CONNECTED.value,
        idempotency_key="call_term_1",
    )
    db_session.add(call1)
    await db_session.commit()
    call1_id = call1.id

    # Attempting to assign same agent while Call 1 is active fails
    call2_rejected = CallRecord(
        campaign_id=campaign_id,
        borrower_id=borrower_id,
        agent_id=agent_id,
        status=CallStatus.RESERVED.value,
        idempotency_key="call_term_2_rejected",
    )
    db_session.add(call2_rejected)
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()

    # Now transition Call 1 to terminal state: COMPLETED
    await db_session.execute(
        update(CallRecord)
        .where(CallRecord.id == call1_id)
        .values(status=CallStatus.COMPLETED.value)
    )
    await db_session.commit()

    # Now a new call (Call 2) can successfully bind to sample_agent because Call 1 dropped out of partial index
    call2 = CallRecord(
        campaign_id=campaign_id,
        borrower_id=borrower_id,
        agent_id=agent_id,
        status=CallStatus.RESERVED.value,
        idempotency_key="call_term_2_success",
    )
    db_session.add(call2)
    await db_session.commit()
    call2_id = call2.id
    assert call2_id is not None

    # Transition Call 2 to FAILED (terminal)
    await db_session.execute(
        update(CallRecord)
        .where(CallRecord.id == call2_id)
        .values(status=CallStatus.FAILED.value)
    )
    await db_session.commit()

    # Call 3 can now bind to sample_agent
    call3 = CallRecord(
        campaign_id=campaign_id,
        borrower_id=borrower_id,
        agent_id=agent_id,
        status=CallStatus.INITIATED.value,
        idempotency_key="call_term_3_success",
    )
    db_session.add(call3)
    await db_session.commit()
    call3_id = call3.id
    assert call3_id is not None

    # Transition Call 3 to CANCELLED (terminal)
    await db_session.execute(
        update(CallRecord)
        .where(CallRecord.id == call3_id)
        .values(status=CallStatus.CANCELLED.value)
    )
    await db_session.commit()

    # Call 4 can now bind to sample_agent
    call4 = CallRecord(
        campaign_id=campaign_id,
        borrower_id=borrower_id,
        agent_id=agent_id,
        status=CallStatus.RINGING.value,
        idempotency_key="call_term_4_success",
    )
    db_session.add(call4)
    await db_session.commit()
    assert call4.id is not None


@pytest.mark.asyncio
async def test_unassigned_calls_do_not_collide(
    db_session: AsyncSession,
    sample_campaign: Campaign,
    sample_borrower: Borrower,
):
    """
    Multiple calls with agent_id = NULL in active states do not conflict with each other.
    """
    c1 = CallRecord(
        campaign_id=sample_campaign.id,
        borrower_id=sample_borrower.id,
        agent_id=None,
        status=CallStatus.QUEUED.value,
        idempotency_key="unassigned_1",
    )
    c2 = CallRecord(
        campaign_id=sample_campaign.id,
        borrower_id=sample_borrower.id,
        agent_id=None,
        status=CallStatus.RESERVED.value,
        idempotency_key="unassigned_2",
    )
    db_session.add_all([c1, c2])
    await db_session.commit()

    assert c1.id is not None
    assert c2.id is not None


@pytest.mark.asyncio
async def test_call_under_reconciliation_or_cancel_requested_retains_uniqueness_protection(
    db_session: AsyncSession,
    sample_campaign: Campaign,
    sample_borrower: Borrower,
    sample_agent: Agent,
):
    """
    CRITICAL CONSTRAINT SAFETY:
    Ensure that every state representing an active, pending, or uncertain provider call
    (specifically CANCEL_REQUESTED, RECONCILIATION_REQUIRED, RECONCILIATION_ESCALATED)
    remains protected by the partial unique index.
    A call under reconciliation cannot be silently released from active-call uniqueness protection.
    """
    campaign_id = sample_campaign.id
    borrower_id = sample_borrower.id
    agent_id = sample_agent.id

    # 1. Call 1 enters CANCEL_REQUESTED
    call1 = CallRecord(
        campaign_id=campaign_id,
        borrower_id=borrower_id,
        agent_id=agent_id,
        status=CallStatus.CANCEL_REQUESTED.value,
        idempotency_key="call_held_cancel_req",
    )
    db_session.add(call1)
    await db_session.commit()
    call1_id = call1.id

    # Attempting to assign agent_id to a new call while in CANCEL_REQUESTED must raise IntegrityError
    call_conflict1 = CallRecord(
        campaign_id=campaign_id,
        borrower_id=borrower_id,
        agent_id=agent_id,
        status=CallStatus.RINGING.value,
        idempotency_key="conflict_1",
    )
    db_session.add(call_conflict1)
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()

    # 2. Call 1 transitions to RECONCILIATION_REQUIRED
    await db_session.execute(
        update(CallRecord)
        .where(CallRecord.id == call1_id)
        .values(status=CallStatus.RECONCILIATION_REQUIRED.value)
    )
    await db_session.commit()

    call_conflict2 = CallRecord(
        campaign_id=campaign_id,
        borrower_id=borrower_id,
        agent_id=agent_id,
        status=CallStatus.RINGING.value,
        idempotency_key="conflict_2",
    )
    db_session.add(call_conflict2)
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()

    # 3. Call 1 transitions to RECONCILIATION_ESCALATED
    await db_session.execute(
        update(CallRecord)
        .where(CallRecord.id == call1_id)
        .values(status=CallStatus.RECONCILIATION_ESCALATED.value)
    )
    await db_session.commit()

    call_conflict3 = CallRecord(
        campaign_id=campaign_id,
        borrower_id=borrower_id,
        agent_id=agent_id,
        status=CallStatus.RINGING.value,
        idempotency_key="conflict_3",
    )
    db_session.add(call_conflict3)
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()

    # 4. Only confirmed terminal CANCELLED releases the uniqueness protection
    await db_session.execute(
        update(CallRecord)
        .where(CallRecord.id == call1_id)
        .values(status=CallStatus.CANCELLED.value)
    )
    await db_session.commit()

    # Now a new active call can bind successfully
    call_success = CallRecord(
        campaign_id=campaign_id,
        borrower_id=borrower_id,
        agent_id=agent_id,
        status=CallStatus.RINGING.value,
        idempotency_key="success_after_authoritative_cancel",
    )
    db_session.add(call_success)
    await db_session.commit()
    assert call_success.id is not None
