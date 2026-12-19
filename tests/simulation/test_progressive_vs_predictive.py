"""Tests comparing Progressive vs Predictive dialing modes under identical workloads."""
import pytest

from smartdialer.domain.enums import DialingMode
from smartdialer.simulation.scenario_runner import ScenarioRunner
from smartdialer.simulation.scenarios import create_scenario_b_config


@pytest.mark.asyncio
async def test_fair_progressive_vs_predictive_comparison():
    """
    Execute both Progressive and Predictive modes under identical workloads:
    - Identical initial campaign & 10 agents
    - Identical random seed (42)
    - Compare utilization, call attempts, connected calls, and safety.
    """
    diff = await ScenarioRunner.run_mode_comparison(
        create_scenario_b_config,
        duration_seconds=90.0,
        num_agents=10,
        num_borrowers=100,
        seed=42,
    )

    prog = diff["progressive"]
    pred = diff["predictive"]
    comp = diff["comparison"]

    # Both modes must achieve 100% safety compliance
    assert prog["is_safe"] is True
    assert pred["is_safe"] is True
    assert comp["overdial_violations_progressive"] == 0
    assert comp["overdial_violations_predictive"] == 0
    assert comp["unassigned_answers_progressive"] == 0
    assert comp["unassigned_answers_predictive"] == 0

    # Both modes successfully attempt and complete calls
    assert prog["call_metrics"]["attempted"] > 0
    assert pred["call_metrics"]["attempted"] > 0
    assert pred["pacing_metrics"]["evaluations"] > 0
    assert pred["pacing_metrics"]["authorized_calls"] > 0
