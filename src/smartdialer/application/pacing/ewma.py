"""Exponentially Weighted Moving Average (EWMA) estimators for dialing telemetry."""
from collections import OrderedDict
from datetime import datetime
import math
import threading
from typing import Optional, Dict, Any, Set


class EWMAEstimator:
    """
    Thread-safe Exponentially Weighted Moving Average (EWMA) estimator.
    
    Formula:
        V^(t) = alpha * V_obs + (1 - alpha) * V^(t-1)
    
    Invariants:
    1. Alpha must strictly satisfy 0 < alpha <= 1.0.
    2. Missing/None observations are rejected, never treated as 0.
    3. Duplicate observations are ignored when an observation_id is provided.
    4. First observation establishes the baseline without distortion if uninitialized.
    5. Thread-safe updates and reads.
    """

    def __init__(
        self,
        alpha: float = 0.3,
        initial_value: Optional[float] = None,
        min_samples: int = 5,
        max_seen_history: int = 10000,
    ):
        if not (0.0 < alpha <= 1.0):
            raise ValueError(f"Alpha must be in (0.0, 1.0], got {alpha}")

        self.alpha = float(alpha)
        self.initial_value = float(initial_value) if initial_value is not None else None
        self._value: Optional[float] = self.initial_value
        self.min_samples = min_samples
        self._sample_count: int = 0
        self._lock = threading.Lock()
        self._seen_ids: OrderedDict[str, None] = OrderedDict()
        self._max_seen_history = max_seen_history

    @property
    def value(self) -> Optional[float]:
        with self._lock:
            return self._value

    @property
    def sample_count(self) -> int:
        with self._lock:
            return self._sample_count

    @property
    def is_warmed_up(self) -> bool:
        with self._lock:
            return self._sample_count >= self.min_samples

    def update(self, observation: float, observation_id: Optional[str] = None) -> float:
        """
        Incorporate a new observation into the EWMA estimate.
        
        Args:
            observation: Numeric observation value. Must not be None or NaN.
            observation_id: Optional deduplication key.
            
        Returns:
            Updated EWMA value.
            
        Raises:
            ValueError: If observation is invalid or missing.
        """
        if observation is None:
            raise ValueError("Observation cannot be None; missing observations must not be treated as zero.")
        
        val = float(observation)
        if math.isnan(val) or math.isinf(val):
            raise ValueError(f"Invalid observation value: {observation}")

        with self._lock:
            if observation_id is not None:
                if observation_id in self._seen_ids:
                    # Duplicate observation: ignore without mutating state
                    return self._value if self._value is not None else val
                self._seen_ids[observation_id] = None
                if len(self._seen_ids) > self._max_seen_history:
                    self._seen_ids.popitem(last=False)

            if self._value is None:
                self._value = val
            else:
                self._value = (self.alpha * val) + ((1.0 - self.alpha) * self._value)

            self._sample_count += 1
            return self._value

    def reset(self, initial_value: Optional[float] = None) -> None:
        """Reset estimator state."""
        with self._lock:
            self.initial_value = float(initial_value) if initial_value is not None else None
            self._value = self.initial_value
            self._sample_count = 0
            self._seen_ids.clear()


class CampaignEWMATracker:
    """Tracks smoothed answer rates and talk times for a specific campaign."""

    def __init__(
        self,
        campaign_id: int,
        alpha_answer: float = 0.3,
        alpha_talk: float = 0.3,
        default_answer_rate: float = 0.20,
        default_talk_time_sec: float = 120.0,
        min_samples: int = 5,
    ):
        self.campaign_id = campaign_id
        self.answer_rate_estimator = EWMAEstimator(
            alpha=alpha_answer,
            initial_value=default_answer_rate,
            min_samples=min_samples,
        )
        self.talk_time_estimator = EWMAEstimator(
            alpha=alpha_talk,
            initial_value=default_talk_time_sec,
            min_samples=min_samples,
        )
        self._lock = threading.Lock()

    @property
    def answer_rate(self) -> float:
        val = self.answer_rate_estimator.value
        return max(0.01, min(1.0, val if val is not None else 0.20))

    @property
    def talk_time_sec(self) -> float:
        val = self.talk_time_estimator.value
        return max(1.0, val if val is not None else 120.0)

    @property
    def sample_count(self) -> int:
        return self.answer_rate_estimator.sample_count

    def record_call_outcome(
        self,
        answered: bool,
        talk_time_seconds: Optional[float] = None,
        call_id: Optional[str] = None,
    ) -> None:
        """
        Record completed call observation.
        
        Args:
            answered: True if borrower answered handset, False otherwise.
            talk_time_seconds: Connected call duration in seconds.
            call_id: Unique call identifier for deduplication.
        """
        with self._lock:
            ans_obs = 1.0 if answered else 0.0
            obs_id = f"ans_{call_id}" if call_id else None
            self.answer_rate_estimator.update(ans_obs, observation_id=obs_id)

            if answered and talk_time_seconds is not None and talk_time_seconds > 0:
                talk_id = f"talk_{call_id}" if call_id else None
                self.talk_time_estimator.update(talk_time_seconds, observation_id=talk_id)

    def get_metrics(self) -> Dict[str, Any]:
        return {
            "campaign_id": self.campaign_id,
            "answer_rate": round(self.answer_rate, 4),
            "talk_time_sec": round(self.talk_time_sec, 2),
            "sample_count": self.sample_count,
            "is_warmed_up": self.answer_rate_estimator.is_warmed_up,
        }


class EWMARegistry:
    """Registry maintaining isolated CampaignEWMATracker instances per campaign."""

    def __init__(self, default_alpha: float = 0.3):
        self.default_alpha = default_alpha
        self._trackers: Dict[int, CampaignEWMATracker] = {}
        self._lock = threading.Lock()

    def get_tracker(
        self,
        campaign_id: int,
        default_answer_rate: float = 0.20,
        default_talk_time_sec: float = 120.0,
    ) -> CampaignEWMATracker:
        with self._lock:
            if campaign_id not in self._trackers:
                self._trackers[campaign_id] = CampaignEWMATracker(
                    campaign_id=campaign_id,
                    alpha_answer=self.default_alpha,
                    alpha_talk=self.default_alpha,
                    default_answer_rate=default_answer_rate,
                    default_talk_time_sec=default_talk_time_sec,
                )
            return self._trackers[campaign_id]

    def reset_campaign(self, campaign_id: int) -> None:
        with self._lock:
            if campaign_id in self._trackers:
                del self._trackers[campaign_id]
