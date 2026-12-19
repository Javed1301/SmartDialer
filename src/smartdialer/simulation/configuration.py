"""Structured simulation configuration models with rigorous input validation."""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Optional, List, Dict, Any

from smartdialer.domain.enums import DialingMode


@dataclass(frozen=True)
class DynamicPeriodConfig:
    """Configures a specific temporal window in Scenario D."""
    start_second: float
    end_second: float
    answer_rate: float
    avg_talk_time_seconds: float
    provider_latency_seconds: float = 0.5
    provider_failure_rate: float = 0.0
    provider_timeout_rate: float = 0.0
    is_outage: bool = False
    active_agent_reduction_pct: float = 0.0  # e.g., 0.3 for 30% drop


@dataclass(frozen=True)
class SimulationConfig:
    """Comprehensive, validated configuration for discrete-event simulation runs."""
    scenario_name: str
    duration_seconds: float
    num_agents: int
    num_borrowers: int
    
    # Dialing mode & pacing
    dialing_mode: DialingMode = DialingMode.PREDICTIVE
    answer_rate: float = 0.20
    avg_talk_time_seconds: float = 120.0
    min_talk_time_seconds: float = 10.0
    ring_duration_seconds: float = 15.0
    call_setup_latency_seconds: float = 0.5
    
    # Provider characteristics
    provider_failure_rate: float = 0.0
    provider_timeout_rate: float = 0.0
    webhook_duplication_rate: float = 0.0
    webhook_reorder_rate: float = 0.0
    
    # Pacing engine parameters
    safety_margin: float = 0.85
    turnover_haircut: float = 0.75
    target_abandonment_rate: float = 0.03
    max_concurrent_calls: int = 0  # 0 = unlimited / bounded by agents
    
    # Cycles & intervals
    pacing_interval_seconds: float = 1.0
    recovery_interval_seconds: float = 10.0
    heartbeat_interval_seconds: float = 15.0
    wrapup_duration_seconds: float = 5.0
    
    # Dynamic periods (used in Scenario D)
    dynamic_periods: List[DynamicPeriodConfig] = field(default_factory=list)
    
    # Random seed
    seed: int = 42

    def __post_init__(self):
        # Default max_concurrent_calls to a safe multiple of agent capacity if unset
        if self.max_concurrent_calls <= 0:
            object.__setattr__(self, "max_concurrent_calls", max(50, self.num_agents * 3))

        # Mandatory validation rules
        if self.duration_seconds <= 0:
            raise ValueError(f"duration_seconds must be positive, got {self.duration_seconds}")
        if self.num_agents <= 0:
            raise ValueError(f"num_agents must be positive, got {self.num_agents}")
        if self.num_borrowers <= 0:
            raise ValueError(f"num_borrowers must be positive, got {self.num_borrowers}")
        if not (0.0 <= self.answer_rate <= 1.0):
            raise ValueError(f"answer_rate must be in [0, 1], got {self.answer_rate}")
        if not (0.0 <= self.provider_failure_rate <= 1.0):
            raise ValueError(f"provider_failure_rate must be in [0, 1], got {self.provider_failure_rate}")
        if not (0.0 <= self.provider_timeout_rate <= 1.0):
            raise ValueError(f"provider_timeout_rate must be in [0, 1], got {self.provider_timeout_rate}")
        if not (0.0 <= self.webhook_duplication_rate <= 1.0):
            raise ValueError(f"webhook_duplication_rate must be in [0, 1], got {self.webhook_duplication_rate}")
        if not (0.0 <= self.webhook_reorder_rate <= 1.0):
            raise ValueError(f"webhook_reorder_rate must be in [0, 1], got {self.webhook_reorder_rate}")
        if self.avg_talk_time_seconds <= 0:
            raise ValueError(f"avg_talk_time_seconds must be positive, got {self.avg_talk_time_seconds}")
        if self.pacing_interval_seconds <= 0:
            raise ValueError(f"pacing_interval_seconds must be positive, got {self.pacing_interval_seconds}")
        if self.recovery_interval_seconds <= 0:
            raise ValueError(f"recovery_interval_seconds must be positive, got {self.recovery_interval_seconds}")
        if self.heartbeat_interval_seconds <= 0:
            raise ValueError(f"heartbeat_interval_seconds must be positive, got {self.heartbeat_interval_seconds}")
        if not (0.0 < self.safety_margin <= 1.0):
            raise ValueError(f"safety_margin must be in (0, 1], got {self.safety_margin}")
        if not (0.0 < self.turnover_haircut <= 1.0):
            raise ValueError(f"turnover_haircut must be in (0, 1], got {self.turnover_haircut}")

    def get_period_for_second(self, second: float) -> Optional[DynamicPeriodConfig]:
        """Find active dynamic period for the given elapsed second."""
        for period in self.dynamic_periods:
            if period.start_second <= second < period.end_second:
                return period
        return None
