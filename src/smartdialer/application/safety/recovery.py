"""Recovery tracker enforcing 15 consecutive 1-Hz healthy samples before restoring predictive dialing."""
from datetime import datetime, timezone
import threading
import time
from typing import Dict, Tuple, Optional


class SafetyRecoveryTracker:
    """
    Tracks safety health samples to govern recovery from fallback or degraded states.
    
    Invariants:
    1. 15 consecutive valid healthy samples are required to recover predictive mode.
    2. Enforces 1 Hz sampling frequency (evaluations arriving within < 1.0s of previous sample are ignored).
    3. Duplicate and out-of-order samples (t <= last_t) are rejected without advancing count.
    4. Missing intervals (gap > max_interval_seconds) break continuity and reset consecutive sequence.
    5. Invalid or stale telemetry does NOT count as healthy, and does NOT reset recovery progress.
    6. Unhealthy samples immediately reset consecutive healthy progress to 0.
    7. Concurrency-safe: concurrent evaluations cannot count the same second twice.
    """

    def __init__(
        self,
        required_healthy_samples: int = 15,
        min_interval_seconds: float = 1.0,
        max_interval_seconds: float = 3.0,
    ):
        self.required_healthy_samples = required_healthy_samples
        self.min_interval_seconds = min_interval_seconds
        self.max_interval_seconds = max_interval_seconds
        self._consecutive_healthy: Dict[int, int] = {}
        self._last_sample_timestamp: Dict[int, float] = {}
        self._is_recovered: Dict[int, bool] = {}
        self._lock = threading.Lock()

    def record_sample(
        self,
        campaign_id: int,
        is_valid: bool,
        is_healthy: bool,
        now_monotonic: Optional[float] = None,
    ) -> Tuple[int, bool]:
        """
        Record a safety observation sample.
        
        Args:
            campaign_id: Campaign identifier.
            is_valid: True if telemetry passed integrity checks.
            is_healthy: True if all safety invariants (drop < 15%, circuit CLOSED, etc.) cleared.
            now_monotonic: Monotonic timestamp for deterministic unit testing.
            
        Returns:
            Tuple of (consecutive_healthy_samples, is_recovered).
        """
        current_time = now_monotonic if now_monotonic is not None else time.monotonic()

        with self._lock:
            last_time = self._last_sample_timestamp.get(campaign_id, 0.0)
            
            # Rule 1: Out-of-order or duplicate timestamps rejected
            if last_time > 0.0 and current_time <= last_time:
                count = self._consecutive_healthy.get(campaign_id, 0)
                recovered = self._is_recovered.get(campaign_id, False)
                return count, recovered

            # Rule 2: Enforce 1 Hz minimum sampling interval policy
            if last_time > 0.0 and (current_time - last_time) < self.min_interval_seconds:
                # Arrived too quickly (< 1.0s): ignore sample without updating count
                count = self._consecutive_healthy.get(campaign_id, 0)
                recovered = self._is_recovered.get(campaign_id, False)
                return count, recovered

            # Rule 3: Invalid/stale sample does NOT count as healthy, but must NOT reset progress
            if not is_valid:
                count = self._consecutive_healthy.get(campaign_id, 0)
                recovered = self._is_recovered.get(campaign_id, False)
                return count, recovered

            # Rule 4: Unhealthy sample resets recovery progress
            if not is_healthy:
                self._consecutive_healthy[campaign_id] = 0
                self._is_recovered[campaign_id] = False
                self._last_sample_timestamp[campaign_id] = current_time
                return 0, False

            # Rule 5: Missing interval detection (gap > max_interval_seconds breaks continuity)
            if last_time > 0.0 and (current_time - last_time) > self.max_interval_seconds:
                # Continuity broken: reset sequence starting with this sample
                current_count = 1
            else:
                current_count = self._consecutive_healthy.get(campaign_id, 0) + 1

            self._consecutive_healthy[campaign_id] = current_count
            self._last_sample_timestamp[campaign_id] = current_time

            recovered = current_count >= self.required_healthy_samples
            self._is_recovered[campaign_id] = recovered
            return current_count, recovered

    def get_status(self, campaign_id: int) -> Tuple[int, bool]:
        """Return (consecutive_healthy_samples, is_recovered) for a campaign."""
        with self._lock:
            count = self._consecutive_healthy.get(campaign_id, 0)
            recovered = self._is_recovered.get(campaign_id, False)
            return count, recovered

    def reset_campaign(self, campaign_id: int) -> None:
        """Reset recovery state for a campaign."""
        with self._lock:
            self._consecutive_healthy[campaign_id] = 0
            self._last_sample_timestamp[campaign_id] = 0.0
            self._is_recovered[campaign_id] = False
