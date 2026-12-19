"""Simulated Circuit Breaker hooked to discrete-event SimulatedClock."""
from collections import deque
import threading
from typing import Optional, Dict, Any

from smartdialer.infrastructure.recovery.circuit_breaker import (
    ProviderCircuitBreaker,
    CircuitBreakerRegistry,
    CircuitState,
)
from smartdialer.simulation.clock import SimulatedClock


class SimulatedCircuitBreaker(ProviderCircuitBreaker):
    """
    Subclass of ProviderCircuitBreaker that delegates time lookups to SimulatedClock
    instead of calling time.monotonic().
    """

    def __init__(
        self,
        provider_name: str,
        clock: SimulatedClock,
        failure_rate_threshold: float = 0.25,
        observation_window_size: int = 20,
        min_samples_to_evaluate: int = 5,
        consecutive_failure_threshold: int = 5,
        cooldown_seconds: float = 15.0,
        half_open_probe_limit: int = 1,
    ):
        super().__init__(
            provider_name=provider_name,
            failure_rate_threshold=failure_rate_threshold,
            observation_window_size=observation_window_size,
            min_samples_to_evaluate=min_samples_to_evaluate,
            consecutive_failure_threshold=consecutive_failure_threshold,
            cooldown_seconds=cooldown_seconds,
            half_open_probe_limit=half_open_probe_limit,
        )
        self._clock = clock

    @property
    def state(self) -> CircuitState:
        with self._thread_lock:
            if self._state == CircuitState.OPEN and self._opened_at is not None:
                if (self._clock.monotonic() - self._opened_at) >= self.cooldown_seconds:
                    return CircuitState.HALF_OPEN
            return self._state

    async def can_execute(self) -> bool:
        async with self._lock:
            with self._thread_lock:
                now = self._clock.monotonic()

                if self._state == CircuitState.CLOSED:
                    self._total_allowed += 1
                    return True

                if self._state == CircuitState.OPEN:
                    if self._opened_at is not None and (now - self._opened_at) >= self.cooldown_seconds:
                        self._state = CircuitState.HALF_OPEN
                        self._active_probes = 1
                        self._total_allowed += 1
                        return True
                    else:
                        self._total_rejected += 1
                        return False

                if self._state == CircuitState.HALF_OPEN:
                    if self._active_probes < self.half_open_probe_limit:
                        self._active_probes += 1
                        self._total_allowed += 1
                        return True
                    else:
                        self._total_rejected += 1
                        return False

                return False

    async def record_result(self, success: bool, is_infrastructure_failure: bool = True) -> None:
        async with self._lock:
            with self._thread_lock:
                now = self._clock.monotonic()

                if self._state == CircuitState.HALF_OPEN:
                    if success or not is_infrastructure_failure:
                        self._state = CircuitState.CLOSED
                        self._opened_at = None
                        self._active_probes = 0
                        self._consecutive_failures = 0
                        self._window.clear()
                    else:
                        self._state = CircuitState.OPEN
                        self._opened_at = now
                        self._active_probes = 0
                        self._trip_count += 1
                    return

                if self._state == CircuitState.OPEN:
                    return

                if self._state == CircuitState.CLOSED:
                    if success:
                        self._window.append(False)
                        self._consecutive_failures = 0
                    else:
                        if not is_infrastructure_failure:
                            return

                        self._window.append(True)
                        self._consecutive_failures += 1

                    failures = sum(1 for f in self._window if f)
                    total_samples = len(self._window)
                    rate = (failures / total_samples) if total_samples > 0 else 0.0

                    should_trip = False
                    if self._consecutive_failures >= self.consecutive_failure_threshold:
                        should_trip = True
                    elif total_samples >= self.min_samples_to_evaluate and rate >= self.failure_rate_threshold:
                        should_trip = True

                    if should_trip:
                        self._state = CircuitState.OPEN
                        self._opened_at = now
                        self._trip_count += 1


class SimulatedCircuitBreakerRegistry(CircuitBreakerRegistry):
    """Registry maintaining SimulatedCircuitBreaker instances bound to a SimulatedClock."""

    def __init__(
        self,
        clock: SimulatedClock,
        failure_rate_threshold: float = 0.25,
        observation_window_size: int = 20,
        min_samples_to_evaluate: int = 5,
        consecutive_failure_threshold: int = 5,
        cooldown_seconds: float = 15.0,
        half_open_probe_limit: int = 1,
    ):
        super().__init__(
            failure_rate_threshold=failure_rate_threshold,
            observation_window_size=observation_window_size,
            min_samples_to_evaluate=min_samples_to_evaluate,
            consecutive_failure_threshold=consecutive_failure_threshold,
            cooldown_seconds=cooldown_seconds,
            half_open_probe_limit=half_open_probe_limit,
        )
        self._clock = clock

    def get(self, provider_name: str) -> SimulatedCircuitBreaker:
        with self._lock:
            if provider_name not in self._breakers:
                self._breakers[provider_name] = SimulatedCircuitBreaker(
                    provider_name=provider_name,
                    clock=self._clock,
                    failure_rate_threshold=self.default_failure_rate_threshold,
                    observation_window_size=self.default_observation_window_size,
                    min_samples_to_evaluate=self.default_min_samples_to_evaluate,
                    consecutive_failure_threshold=self.default_consecutive_failure_threshold,
                    cooldown_seconds=self.default_cooldown_seconds,
                    half_open_probe_limit=self.default_half_open_probe_limit,
                )
            return self._breakers[provider_name]
