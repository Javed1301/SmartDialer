"""Unit tests for ProviderCircuitBreaker and CircuitBreakerRegistry."""
import asyncio
import time
import pytest

from smartdialer.infrastructure.recovery.circuit_breaker import (
    ProviderCircuitBreaker,
    CircuitState,
    CircuitBreakerRegistry,
)


@pytest.mark.asyncio
async def test_circuit_breaker_closed_to_open_on_failures():
    """Verify circuit trips from CLOSED to OPEN when consecutive infrastructure failures occur."""
    breaker = ProviderCircuitBreaker(
        provider_name="test_carrier",
        consecutive_failure_threshold=3,
        observation_window_size=10,
        cooldown_seconds=0.2,
    )
    assert breaker.state == CircuitState.CLOSED
    assert await breaker.can_execute() is True

    # 2 failures -> still CLOSED
    await breaker.record_result(success=False, is_infrastructure_failure=True)
    await breaker.record_result(success=False, is_infrastructure_failure=True)
    assert breaker.state == CircuitState.CLOSED
    assert await breaker.can_execute() is True

    # 3rd failure -> trips to OPEN
    await breaker.record_result(success=False, is_infrastructure_failure=True)
    assert breaker.state == CircuitState.OPEN
    assert await breaker.can_execute() is False


@pytest.mark.asyncio
async def test_circuit_breaker_open_rejects_without_invoking():
    """Verify that while in OPEN state, can_execute returns False immediately."""
    breaker = ProviderCircuitBreaker(
        provider_name="test_carrier",
        consecutive_failure_threshold=1,
        cooldown_seconds=10.0,
    )
    await breaker.record_result(success=False, is_infrastructure_failure=True)
    assert breaker.state == CircuitState.OPEN

    # Multiple calls must be rejected
    for _ in range(5):
        assert await breaker.can_execute() is False


@pytest.mark.asyncio
async def test_circuit_breaker_open_to_half_open_after_cooldown():
    """Verify that after cooldown elapsed, the circuit allows a canary probe in HALF_OPEN state."""
    breaker = ProviderCircuitBreaker(
        provider_name="test_carrier",
        consecutive_failure_threshold=1,
        cooldown_seconds=0.05,
        half_open_probe_limit=1,
    )
    await breaker.record_result(success=False, is_infrastructure_failure=True)
    assert breaker.state == CircuitState.OPEN

    # Wait for cooldown
    await asyncio.sleep(0.06)

    # First call transitions to HALF_OPEN and is allowed
    assert await breaker.can_execute() is True
    assert breaker.state == CircuitState.HALF_OPEN

    # Second concurrent call before probe completes is rejected (probe limit = 1)
    assert await breaker.can_execute() is False


@pytest.mark.asyncio
async def test_successful_probe_closes_circuit():
    """Verify that a successful trial probe closes the circuit and resets failure counters."""
    breaker = ProviderCircuitBreaker(
        provider_name="test_carrier",
        consecutive_failure_threshold=1,
        cooldown_seconds=0.05,
        half_open_probe_limit=1,
    )
    await breaker.record_result(success=False, is_infrastructure_failure=True)
    assert breaker.state == CircuitState.OPEN

    await asyncio.sleep(0.06)
    assert await breaker.can_execute() is True
    assert breaker.state == CircuitState.HALF_OPEN

    # Probe succeeds
    await breaker.record_result(success=True)
    assert breaker.state == CircuitState.CLOSED
    assert await breaker.can_execute() is True


@pytest.mark.asyncio
async def test_failed_probe_reopens_circuit():
    """Verify that a failed trial probe reopens the circuit and resets cooldown."""
    breaker = ProviderCircuitBreaker(
        provider_name="test_carrier",
        consecutive_failure_threshold=1,
        cooldown_seconds=0.05,
        half_open_probe_limit=1,
    )
    await breaker.record_result(success=False, is_infrastructure_failure=True)
    assert breaker.state == CircuitState.OPEN

    await asyncio.sleep(0.06)
    assert await breaker.can_execute() is True  # enters HALF_OPEN

    # Probe fails
    await breaker.record_result(success=False, is_infrastructure_failure=True)
    assert breaker.state == CircuitState.OPEN
    assert await breaker.can_execute() is False


@pytest.mark.asyncio
async def test_probe_limit_enforced_under_concurrency():
    """Verify that half-open probe limit is strictly enforced when multiple workers compete."""
    breaker = ProviderCircuitBreaker(
        provider_name="test_carrier",
        consecutive_failure_threshold=1,
        cooldown_seconds=0.02,
        half_open_probe_limit=1,
    )
    await breaker.record_result(success=False, is_infrastructure_failure=True)
    assert breaker.state == CircuitState.OPEN

    await asyncio.sleep(0.03)

    # 10 concurrent requests attempting to probe
    results = await asyncio.gather(*(breaker.can_execute() for _ in range(10)))
    allowed_count = sum(1 for r in results if r)
    assert allowed_count == 1  # Exactly 1 canary permitted


@pytest.mark.asyncio
async def test_independent_circuit_states_per_provider():
    """Verify different providers maintain completely independent circuit states."""
    registry = CircuitBreakerRegistry(consecutive_failure_threshold=2, cooldown_seconds=5.0)
    breaker_a = registry.get("provider_alpha")
    breaker_b = registry.get("provider_beta")

    # Trip provider_alpha
    await breaker_a.record_result(success=False, is_infrastructure_failure=True)
    await breaker_a.record_result(success=False, is_infrastructure_failure=True)

    assert breaker_a.state == CircuitState.OPEN
    assert await breaker_a.can_execute() is False

    # provider_beta must remain CLOSED and operational
    assert breaker_b.state == CircuitState.CLOSED
    assert await breaker_b.can_execute() is True


@pytest.mark.asyncio
async def test_business_rejections_do_not_trip_circuit():
    """Verify business-level rejections (e.g. invalid phone number) do not count as infra failure."""
    breaker = ProviderCircuitBreaker(
        provider_name="test_carrier",
        consecutive_failure_threshold=3,
        observation_window_size=10,
    )

    # 10 business-level rejections
    for _ in range(10):
        await breaker.record_result(success=False, is_infrastructure_failure=False)

    assert breaker.state == CircuitState.CLOSED
    assert await breaker.can_execute() is True
    metrics = breaker.get_metrics()
    assert metrics["window_failures"] == 0
