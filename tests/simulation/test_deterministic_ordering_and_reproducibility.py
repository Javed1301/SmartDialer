"""Tests for deterministic event ordering and simulation reproducibility across seeds."""
import asyncio
from datetime import datetime, timezone, timedelta
import pytest

from smartdialer.domain.enums import DialingMode
from smartdialer.simulation.clock import SimulatedClock
from smartdialer.simulation.event_queue import SimulationEventQueue
from smartdialer.simulation.models import SimulationEvent, EventType, EventPriority
from smartdialer.simulation.configuration import SimulationConfig
from smartdialer.simulation.engine import DiscreteEventSimulationEngine
from smartdialer.simulation.scenarios import create_scenario_a_config


def test_clock_monotonic_and_datetime_advancement():
    """Test SimulatedClock advances UTC datetime and monotonic seconds in sync."""
    start_dt = datetime(2026, 6, 1, 10, 0, 0, tzinfo=timezone.utc)
    clock = SimulatedClock(initial_datetime=start_dt, initial_monotonic=100.0)

    assert clock.now() == start_dt
    assert clock.monotonic() == 100.0
    assert clock.elapsed_seconds() == 0.0

    clock.advance(15.5)
    assert clock.now() == start_dt + timedelta(seconds=15.5)
    assert clock.monotonic() == 115.5
    assert clock.elapsed_seconds() == 15.5

    with pytest.raises(ValueError, match="backwards"):
        clock.advance(-1.0)


def test_event_queue_deterministic_ordering():
    """
    Test that SimulationEventQueue orders strictly by:
    1. Timestamp
    2. Priority (lower value = higher priority)
    3. Monotonic sequence_id (FIFO)
    """
    queue = SimulationEventQueue()
    t1 = datetime(2026, 1, 1, 9, 0, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 1, 1, 9, 0, 5, tzinfo=timezone.utc)

    # Schedule items with same timestamp t1 but different priorities and submission orders
    e1 = queue.schedule(EventType.PACING_EVALUATION, t1, priority=EventPriority.LOW, description="Low priority t1")
    e2 = queue.schedule(EventType.WEBHOOK_DELIVERY, t1, priority=EventPriority.HIGH, description="High priority t1")
    e3 = queue.schedule(EventType.AGENT_HEARTBEAT, t2, priority=EventPriority.BACKGROUND, description="Background t2")
    e4 = queue.schedule(EventType.OUTBOX_DISPATCH, t1, priority=EventPriority.HIGH, description="High priority t1 second")

    assert len(queue) == 4

    # 1. First out must be e2 (t1, HIGH priority, first FIFO)
    p1 = queue.pop()
    assert p1.description == "High priority t1"

    # 2. Second out must be e4 (t1, HIGH priority, second FIFO)
    p2 = queue.pop()
    assert p2.description == "High priority t1 second"

    # 3. Third out must be e1 (t1, LOW priority)
    p3 = queue.pop()
    assert p3.description == "Low priority t1"

    # 4. Fourth out must be e3 (t2)
    p4 = queue.pop()
    assert p4.description == "Background t2"

    assert queue.is_empty()


@pytest.mark.asyncio
async def test_reproducibility_with_identical_seeds():
    """
    Two independent simulation runs with identical configuration and seed
    MUST yield 100% identical event sequences, call metrics, and utilization.
    """
    config1 = create_scenario_a_config(
        dialing_mode=DialingMode.PREDICTIVE,
        duration_seconds=60.0,
        num_agents=5,
        num_borrowers=50,
        seed=1337,
    )
    config2 = create_scenario_a_config(
        dialing_mode=DialingMode.PREDICTIVE,
        duration_seconds=60.0,
        num_agents=5,
        num_borrowers=50,
        seed=1337,
    )

    engine1 = DiscreteEventSimulationEngine(config1)
    await engine1.initialize()
    res1 = await engine1.run()
    await engine1.close()

    engine2 = DiscreteEventSimulationEngine(config2)
    await engine2.initialize()
    res2 = await engine2.run()
    await engine2.close()

    # Assert exact equality across all core metrics
    assert res1.calls_attempted == res2.calls_attempted
    assert res1.calls_submitted == res2.calls_submitted
    assert res1.calls_answered == res2.calls_answered
    assert res1.calls_connected == res2.calls_connected
    assert res1.calls_completed == res2.calls_completed
    assert res1.calls_failed == res2.calls_failed
    assert res1.pacing_evaluations == res2.pacing_evaluations
    assert res1.proposed_calls == res2.proposed_calls
    assert res1.authorized_calls == res2.authorized_calls
    assert round(res1.agent_utilization, 6) == round(res2.agent_utilization, 6)
    assert res1.is_safe() is True
    assert res2.is_safe() is True
