"""Provider Circuit Breaker implementing sliding-window failure tracking and health gates."""
import asyncio
from collections import deque
from enum import Enum
import threading
import time
from typing import Optional, Dict, Any


class CircuitState(str, Enum):
    """Circuit breaker states."""
    CLOSED = "CLOSED"         # Normal operation: traffic allowed
    OPEN = "OPEN"             # Tripped: traffic rejected fast
    HALF_OPEN = "HALF_OPEN"   # Canary probing: bounded trial traffic allowed


class ProviderCircuitBreaker:
    """
    Sliding-window circuit breaker protecting dialing operations from cascading
    carrier outages or severe degradations.
    
    Invariants:
    1. Distinguishes provider infrastructure failures from business-level rejections.
    2. Concurrency-safe state transitions via atomic locks.
    3. Provider-specific independent circuit state.
    4. Bounded half-open probe enforcement.
    """

    def __init__(
        self,
        provider_name: str,
        failure_rate_threshold: float = 0.25,
        observation_window_size: int = 20,
        min_samples_to_evaluate: int = 5,
        consecutive_failure_threshold: int = 5,
        cooldown_seconds: float = 15.0,
        half_open_probe_limit: int = 1,
    ):
        self.provider_name = provider_name
        self.failure_rate_threshold = failure_rate_threshold
        self.observation_window_size = observation_window_size
        self.min_samples_to_evaluate = min_samples_to_evaluate
        self.consecutive_failure_threshold = consecutive_failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self.half_open_probe_limit = half_open_probe_limit

        self._state = CircuitState.CLOSED
        self._opened_at: Optional[float] = None
        self._active_probes = 0
        self._consecutive_failures = 0
        self._window: deque = deque(maxlen=observation_window_size)
        self._lock = asyncio.Lock()
        self._thread_lock = threading.RLock()

        # Telemetry
        self._total_allowed = 0
        self._total_rejected = 0
        self._trip_count = 0

    @property
    def state(self) -> CircuitState:
        with self._thread_lock:
            # Check for automatic timeout from OPEN to HALF_OPEN on read
            if self._state == CircuitState.OPEN and self._opened_at is not None:
                if (time.monotonic() - self._opened_at) >= self.cooldown_seconds:
                    return CircuitState.HALF_OPEN
            return self._state

    async def can_execute(self) -> bool:
        """
        Determine if a request to this provider is permitted.
        
        Concurrency-safe evaluation:
        - CLOSED: True.
        - OPEN: False, unless cooldown has elapsed, transitioning to HALF_OPEN.
        - HALF_OPEN: True only if active probe count < half_open_probe_limit.
        """
        async with self._lock:
            with self._thread_lock:
                now = time.monotonic()

                if self._state == CircuitState.CLOSED:
                    self._total_allowed += 1
                    return True

                if self._state == CircuitState.OPEN:
                    if self._opened_at is not None and (now - self._opened_at) >= self.cooldown_seconds:
                        # Cooldown elapsed -> transition to HALF_OPEN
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
                        # Probe limit saturated; wait for pending canary probe
                        self._total_rejected += 1
                        return False

                return False

    async def record_result(self, success: bool, is_infrastructure_failure: bool = True) -> None:
        """
        Record the outcome of a provider request.
        
        Args:
            success: Whether the provider accepted/succeeded.
            is_infrastructure_failure: True if the failure is infrastructure-level
                (e.g. timeout, 5xx, socket hangup) rather than a business-level rejection
                (e.g. invalid phone number, DNC list).
        """
        async with self._lock:
            with self._thread_lock:
                now = time.monotonic()

                if self._state == CircuitState.HALF_OPEN:
                    if success or not is_infrastructure_failure:
                        # Canary trial succeeded or produced a valid business response from switch -> Close circuit
                        self._state = CircuitState.CLOSED
                        self._opened_at = None
                        self._active_probes = 0
                        self._consecutive_failures = 0
                        self._window.clear()
                    else:
                        # Canary trial failed with infrastructure error -> Reopen circuit and reset cooldown
                        self._state = CircuitState.OPEN
                        self._opened_at = now
                        self._active_probes = 0
                        self._trip_count += 1
                    return

                if self._state == CircuitState.OPEN:
                    # Stale in-flight results arriving while circuit is OPEN must NEVER close or modify it
                    return

                if self._state == CircuitState.CLOSED:
                    if success:
                        self._window.append(False)
                        self._consecutive_failures = 0
                    else:
                        if not is_infrastructure_failure:
                            # Valid business-level rejection does NOT count as infrastructure failure
                            return

                        self._window.append(True)
                        self._consecutive_failures += 1

                    # Evaluate trip condition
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

    def reset(self) -> None:
        """Reset circuit breaker to clean CLOSED state."""
        with self._thread_lock:
            self._state = CircuitState.CLOSED
            self._opened_at = None
            self._active_probes = 0
            self._consecutive_failures = 0
            self._window.clear()

    def get_metrics(self) -> Dict[str, Any]:
        """Return diagnostic metrics."""
        with self._thread_lock:
            total_samples = len(self._window)
            failures = sum(1 for f in self._window if f)
            rate = (failures / total_samples) if total_samples > 0 else 0.0
            return {
                "provider_name": self.provider_name,
                "state": self.state.value,
                "window_size": total_samples,
                "window_failures": failures,
                "failure_rate": rate,
                "consecutive_failures": self._consecutive_failures,
                "trip_count": self._trip_count,
                "total_allowed": self._total_allowed,
                "total_rejected": self._total_rejected,
            }


class CircuitBreakerRegistry:
    """Registry maintaining independent ProviderCircuitBreaker instances per provider."""

    def __init__(
        self,
        failure_rate_threshold: float = 0.25,
        observation_window_size: int = 20,
        min_samples_to_evaluate: int = 5,
        consecutive_failure_threshold: int = 5,
        cooldown_seconds: float = 15.0,
        half_open_probe_limit: int = 1,
    ):
        self.default_failure_rate_threshold = failure_rate_threshold
        self.default_observation_window_size = observation_window_size
        self.default_min_samples_to_evaluate = min_samples_to_evaluate
        self.default_consecutive_failure_threshold = consecutive_failure_threshold
        self.default_cooldown_seconds = cooldown_seconds
        self.default_half_open_probe_limit = half_open_probe_limit
        self._breakers: Dict[str, ProviderCircuitBreaker] = {}
        self._lock = threading.Lock()

    def get(self, provider_name: str) -> ProviderCircuitBreaker:
        """Get or create the circuit breaker for the specified provider."""
        with self._lock:
            if provider_name not in self._breakers:
                self._breakers[provider_name] = ProviderCircuitBreaker(
                    provider_name=provider_name,
                    failure_rate_threshold=self.default_failure_rate_threshold,
                    observation_window_size=self.default_observation_window_size,
                    min_samples_to_evaluate=self.default_min_samples_to_evaluate,
                    consecutive_failure_threshold=self.default_consecutive_failure_threshold,
                    cooldown_seconds=self.default_cooldown_seconds,
                    half_open_probe_limit=self.default_half_open_probe_limit,
                )
            return self._breakers[provider_name]

    def register(self, breaker: ProviderCircuitBreaker) -> None:
        """Explicitly register a configured circuit breaker instance."""
        with self._lock:
            self._breakers[breaker.provider_name] = breaker

    def reset_all(self) -> None:
        """Reset all circuit breakers."""
        with self._lock:
            for b in self._breakers.values():
                b.reset()
