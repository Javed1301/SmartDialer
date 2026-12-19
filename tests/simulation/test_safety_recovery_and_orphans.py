"""Tests for Safety Controller fallbacks, stale lease recovery, and zero-orphan compliance."""
import asyncio
from datetime import datetime, timezone, timedelta
import pytest
from sqlalchemy import select, update

from smartdialer.domain.models import Agent, Borrower, CallRecord, Campaign
from smartdialer.domain.enums import AgentStatus, CallStatus, DialingMode, CampaignStatus, BorrowerStatus
from smartdialer.simulation.clock import SimulatedClock
from smartdialer.simulation.event_queue import SimulationEventQueue
from smartdialer.simulation.configuration import SimulationConfig
from smartdialer.simulation.engine import DiscreteEventSimulationEngine
from smartdialer.infrastructure.recovery.circuit_breaker import CircuitState


@pytest.mark.asyncio
async def test_safety_controller_rejection_on_circuit_trip():
    """
    Verify that when the carrier circuit breaker trips (OPEN),
    the PredictivePacingEngine suspends proposals and SafetyController rejects or clamps dials.
    """
    config = SimulationConfig(
        scenario_name="Circuit_Trip_Safety_Test",
        duration_seconds=30.0,
        num_agents=5,
        num_borrowers=50,
        dialing_mode=DialingMode.PREDICTIVE,
        answer_rate=0.5,
        avg_talk_time_seconds=60.0,
        seed=42,
    )

    engine = DiscreteEventSimulationEngine(config)
    await engine.initialize()

    # Manually trip circuit breaker to OPEN
    cb = engine.circuit_registry.get("simulated_carrier")
    for _ in range(10):
        await cb.record_result(success=False, is_infrastructure_failure=True)
    assert cb.state == CircuitState.OPEN

    # Run one predictive evaluation
    await engine._execute_predictive_cycle(engine.clock.now())

    # Proposal should be 0 calls and rejected due to OPEN circuit
    assert engine.metrics.proposed_calls == 0 or engine.metrics.rejected_proposals > 0
    await engine.close()


@pytest.mark.asyncio
async def test_stale_lease_recovery_and_zero_orphan_compliance():
    """
    Verify that expired pre-dispatch reservations are cleanly reclaimed by RecoveryService
    without releasing occupied post-dispatch calls or leaving orphaned records.
    """
    config = SimulationConfig(
        scenario_name="Recovery_Lease_Test",
        duration_seconds=40.0,
        num_agents=5,
        num_borrowers=50,
        dialing_mode=DialingMode.PROGRESSIVE,
        answer_rate=0.5,
        seed=42,
    )

    engine = DiscreteEventSimulationEngine(config)
    await engine.initialize()

    now = engine.clock.now()

    # Create an artificially expired pre-dispatch reservation
    alloc_res = await engine.allocator.allocate(
        campaign_id=engine.campaign_id,
        lease_duration_seconds=10.0,
        now=now,
    )
    assert alloc_res.success is True

    # Advance clock past lease expiry (e.g. 15 seconds) WITHOUT dispatching the call
    engine.clock.advance(15.0)
    later_now = engine.clock.now()

    # Run recovery sweep
    sweep_res = await engine.recovery_service.run_once(now=later_now)
    assert sweep_res.pre_dispatch_reclaimed_calls >= 1
    assert sweep_res.pre_dispatch_reclaimed_agents >= 1

    # Check agent was restored to AVAILABLE
    async with engine.session_factory() as session:
        agent = await session.get(Agent, alloc_res.agent_id)
        assert agent.status == AgentStatus.AVAILABLE.value
        call = await session.get(CallRecord, alloc_res.call_id)
        assert call.status == CallStatus.CANCELLED.value

    # Verify zero orphan answered calls
    metrics = await engine._compile_final_metrics(later_now)
    assert metrics.orphan_answered_calls == 0
    assert metrics.is_safe() is True

    await engine.close()
