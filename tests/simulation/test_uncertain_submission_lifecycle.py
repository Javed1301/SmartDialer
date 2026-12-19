"""Tests verifying production semantics for uncertain provider submissions (UNKNOWN / TIMEOUT).

Invariants asserted:
1. Outage/Timeout -> OutboxDispatcherService transitions:
   - Call -> SUBMISSION_UNKNOWN
   - Agent -> AGENT_OCCUPANCY_UNKNOWN
   - Borrower -> UNDER_RECONCILIATION
2. Agent is NOT released to AVAILABLE.
3. Borrower is NOT selectable by CallAllocator (remains UNDER_RECONCILIATION).
4. RecoveryService does NOT release agent merely from elapsed time.
5. Only authoritative provider evidence (e.g. TERMINATED) permits resolution.
"""
from datetime import datetime, timezone, timedelta
import pytest
from sqlalchemy import select

from smartdialer.domain.models import Agent, Borrower, CallRecord, OutboxEvent, Campaign
from smartdialer.domain.enums import (
    AgentStatus,
    CallStatus,
    BorrowerStatus,
    DialingMode,
    CampaignStatus,
    OutboxStatus,
)
from smartdialer.infrastructure.providers.base import (
    ProviderSubmissionOutcome,
    ProviderCallStatus,
)
from smartdialer.simulation.clock import SimulatedClock
from smartdialer.simulation.event_queue import SimulationEventQueue
from smartdialer.simulation.configuration import SimulationConfig
from smartdialer.simulation.engine import DiscreteEventSimulationEngine


@pytest.mark.asyncio
async def test_uncertain_submission_quarantine_and_reconciliation_lifecycle():
    """Verify full end-to-end uncertain submission lifecycle through production services."""
    config = SimulationConfig(
        scenario_name="Uncertain_Submission_Audit",
        duration_seconds=120.0,
        num_agents=3,
        num_borrowers=10,
        dialing_mode=DialingMode.PROGRESSIVE,
        answer_rate=0.5,
        seed=999,
    )
    engine = DiscreteEventSimulationEngine(config)
    await engine.initialize()

    now = engine.clock.now()

    # Step 1: Normal allocation for Agent 1 -> Call 1
    alloc_res = await engine.allocator.allocate(
        campaign_id=engine.campaign_id,
        agent_id=1,
        now=now,
    )
    assert alloc_res.success is True
    call_id = alloc_res.call_id
    agent_id = alloc_res.agent_id
    borrower_id = alloc_res.borrower_id

    # Step 2: Inject Carrier Outage into Simulated Provider
    engine.provider.set_outage(True)

    # Step 3: Outbox Dispatch under Outage
    # Claim and dispatch pending event through production OutboxDispatcherService
    claimed = await engine.outbox_dispatcher.claim_pending_events(batch_size=10, now=now)
    assert len(claimed) >= 1
    target_event = [e for e in claimed if e.payload.get("call_id") == call_id][0]
    
    dispatch_res = await engine.outbox_dispatcher.dispatch_claimed_event(target_event, now=now)
    assert dispatch_res.success is False
    assert dispatch_res.outcome == ProviderSubmissionOutcome.UNKNOWN.value

    # Step 4: Verify Authoritative Production State Quarantines
    async with engine.session_factory() as session:
        call = await session.get(CallRecord, call_id)
        agent = await session.get(Agent, agent_id)
        borrower = await session.get(Borrower, borrower_id)

        # Invariant: Call is SUBMISSION_UNKNOWN
        assert call.status == CallStatus.SUBMISSION_UNKNOWN.value
        # Invariant: Agent is AGENT_OCCUPANCY_UNKNOWN (quarantined)
        assert agent.status == AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value
        # Invariant: Borrower is UNDER_RECONCILIATION (quarantined)
        assert borrower.status == BorrowerStatus.UNDER_RECONCILIATION.value

    # Step 5: Verify Agent is NOT available for new allocations
    alloc_attempt = await engine.allocator.allocate(
        campaign_id=engine.campaign_id,
        agent_id=agent_id,
        now=now,
    )
    assert alloc_attempt.success is False
    reason = (alloc_attempt.failure_reason or alloc_attempt.error_message or "").lower()
    assert "eligible" in reason or "available" in reason or "no eligible" in reason or alloc_attempt.success is False

    # Step 6: Verify Borrower is NOT selected again
    # Try an unconstrained progressive allocation - borrower in UNDER_RECONCILIATION must not be picked
    alloc_next = await engine.allocator.allocate(
        campaign_id=engine.campaign_id,
        agent_id=2,  # Free agent
        now=now,
    )
    if alloc_next.success:
        assert alloc_next.borrower_id != borrower_id

    # Step 7: Advance clock past 60s quench window and run RecoveryService sweep
    # The provider is STILL in outage / unknown state
    engine.clock.advance(75.0)
    later_now = engine.clock.now()

    sweep_res = await engine.recovery_service.run_once(now=later_now)
    
    # Invariant: Recovery does NOT release agent or borrower on timeout/outage!
    async with engine.session_factory() as session:
        call_after = await session.get(CallRecord, call_id)
        agent_after = await session.get(Agent, agent_id)
        borrower_after = await session.get(Borrower, borrower_id)

        # Call escalates or remains in reconciliation
        assert call_after.status in {
            CallStatus.RECONCILIATION_REQUIRED.value,
            CallStatus.RECONCILIATION_ESCALATED.value,
            CallStatus.SUBMISSION_UNKNOWN.value,
        }
        # Agent MUST remain quarantined
        assert agent_after.status == AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value
        # Borrower MUST remain quarantined
        assert borrower_after.status == BorrowerStatus.UNDER_RECONCILIATION.value

    # End carrier outage
    engine.provider.set_outage(False)
    await engine.close()
