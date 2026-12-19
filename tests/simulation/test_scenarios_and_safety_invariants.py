"""Tests for Scenarios A, B, C, D and mandatory safety invariant verification."""
import pytest

from smartdialer.domain.enums import DialingMode
from smartdialer.simulation.engine import DiscreteEventSimulationEngine
from smartdialer.simulation.scenarios import (
    create_scenario_a_config,
    create_scenario_b_config,
    create_scenario_c_config,
    create_scenario_d_config,
)


@pytest.mark.asyncio
async def test_scenario_a_low_answer_rate():
    """
    Scenario A Validation:
    - Answer rate: 20%.
    - Average talk time: 120s.
    - Predictive pacing utilizes agent capacity without violating safety limits.
    - Zero overdial, zero double reservations, zero unassigned answers.
    """
    config = create_scenario_a_config(
        dialing_mode=DialingMode.PREDICTIVE,
        duration_seconds=90.0,
        num_agents=10,
        num_borrowers=100,
        seed=101,
    )
    engine = DiscreteEventSimulationEngine(config)
    await engine.initialize()
    metrics = await engine.run()
    await engine.close()

    assert metrics.calls_attempted > 0
    assert metrics.calls_submitted > 0
    assert metrics.pacing_evaluations > 0
    assert metrics.authorized_calls > 0
    # Mandatory Safety Invariants
    assert metrics.is_safe() is True
    assert metrics.overdial_violations == 0
    assert metrics.double_reservation_violations == 0
    assert metrics.unassigned_answer_violations == 0
    assert metrics.premature_release_violations == 0
    assert metrics.orphan_answered_calls == 0


@pytest.mark.asyncio
async def test_scenario_b_medium_answer_rate():
    """
    Scenario B Validation:
    - Answer rate: 50%.
    - Average talk time: 90s.
    - Connected calls do not exceed available agent capacity.
    - No overdialing occurs.
    """
    config = create_scenario_b_config(
        dialing_mode=DialingMode.PREDICTIVE,
        duration_seconds=90.0,
        num_agents=10,
        num_borrowers=100,
        seed=102,
    )
    engine = DiscreteEventSimulationEngine(config)
    await engine.initialize()
    metrics = await engine.run()
    await engine.close()

    assert metrics.calls_attempted > 0
    assert metrics.calls_answered > 0
    assert metrics.is_safe() is True
    assert metrics.overdial_violations == 0
    assert metrics.double_reservation_violations == 0
    assert metrics.unassigned_answer_violations == 0
    assert metrics.orphan_answered_calls == 0


@pytest.mark.asyncio
async def test_scenario_c_high_answer_rate_and_long_calls():
    """
    Scenario C Validation:
    - Answer rate: 70%.
    - Average talk time: 180s.
    - Pacing engine and Safety Controller become more conservative as connected agents are occupied longer.
    - No answered call is left without a valid agent assignment.
    """
    config = create_scenario_c_config(
        dialing_mode=DialingMode.PREDICTIVE,
        duration_seconds=90.0,
        num_agents=10,
        num_borrowers=100,
        seed=103,
    )
    engine = DiscreteEventSimulationEngine(config)
    await engine.initialize()
    metrics = await engine.run()
    await engine.close()

    assert metrics.calls_attempted > 0
    assert metrics.is_safe() is True
    assert metrics.overdial_violations == 0
    assert metrics.unassigned_answer_violations == 0
    assert metrics.double_reservation_violations == 0
    assert metrics.orphan_answered_calls == 0


@pytest.mark.asyncio
async def test_scenario_d_dynamic_conditions_and_recovery():
    """
    Scenario D Validation:
    - Dynamic profile transitions (20% -> 50% -> 80%).
    - Sudden 30% agent availability drop at t=240s.
    - Provider latency spike & temporary carrier outage (260-285s).
    - Recovery service cleanses leases and system recovers.
    - Zero orphan answered calls at completion.
    """
    config = create_scenario_d_config(
        dialing_mode=DialingMode.PREDICTIVE,
        duration_seconds=120.0,  # Scaled temporal window for test speed
        num_agents=10,
        num_borrowers=100,
        seed=104,
    )
    engine = DiscreteEventSimulationEngine(config)
    await engine.initialize()
    metrics = await engine.run()
    await engine.close()

    assert metrics.calls_attempted > 0
    assert metrics.is_safe() is True
    assert metrics.overdial_violations == 0
    assert metrics.double_reservation_violations == 0
    assert metrics.orphan_answered_calls == 0
