"""Tests for LoadBenchmarkRunner scales and metric collection."""
import pytest

from smartdialer.simulation.benchmarks.load_benchmark import LoadBenchmarkRunner


@pytest.mark.asyncio
async def test_load_benchmark_100_agents():
    """Verify that the 100-agent load benchmark runs cleanly and measures throughput."""
    res = await LoadBenchmarkRunner.run_scale(
        agents=100,
        duration_seconds=10.0,
        borrowers_per_agent=2,
        seed=42,
    )

    assert res.target_agents == 100
    assert res.executed_agents == 100
    assert res.total_events_processed > 0
    assert res.event_throughput_events_per_sec > 0.0
    assert res.wall_clock_seconds > 0.0
    assert res.peak_memory_mb > 0.0
    assert res.status == "COMPLETED"
