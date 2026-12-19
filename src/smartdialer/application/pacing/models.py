"""Data Transfer Objects and Contracts for Predictive Pacing."""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional
import uuid


@dataclass(frozen=True)
class PacingTelemetry:
    """Live telemetry snapshot provided to the Predictive Pacing Engine."""
    campaign_id: int
    available_agents: int           # Aa: Idle agents ready to accept calls immediately
    connected_agents: int           # Ac: Busy agents currently engaged on connected calls
    ringing_calls: int              # Cr: Calls currently ringing in telecom network
    initiated_calls: int = 0        # In-flight calls submitted to carrier but not yet ringing
    ewma_answer_rate: float = 0.20  # R_ans: Smoothed historical answer probability (0.01 to 1.0)
    ewma_talk_time_sec: float = 120.0 # T_talk: Smoothed average agent call duration in seconds
    ring_time_sec: float = 25.0     # T_ring: Expected ring/setup duration in seconds
    provider_latency_ms: float = 100.0 # L_provider: Carrier round-trip setup latency
    provider_error_rate: float = 0.0 # E_rate: Carrier submission error rate
    circuit_state: str = "CLOSED"   # CLOSED, OPEN, HALF_OPEN
    campaign_max_concurrent: int = 10 # M_campaign: Max simultaneous calls permitted
    target_abandonment_rate: float = 0.03 # Target max abandonment rate (e.g. 3%)
    sample_count: int = 50          # Number of historical call observations
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def validate(self) -> List[str]:
        """Validate telemetry values; return list of issues if invalid."""
        issues = []
        if self.available_agents < 0:
            issues.append("available_agents cannot be negative")
        if self.connected_agents < 0:
            issues.append("connected_agents cannot be negative")
        if self.ringing_calls < 0:
            issues.append("ringing_calls cannot be negative")
        if self.initiated_calls < 0:
            issues.append("initiated_calls cannot be negative")
        if not (0.0 < self.ewma_answer_rate <= 1.0):
            issues.append(f"ewma_answer_rate out of range (0.0, 1.0]: {self.ewma_answer_rate}")
        if self.ewma_talk_time_sec <= 0.0:
            issues.append(f"ewma_talk_time_sec must be positive: {self.ewma_talk_time_sec}")
        if self.campaign_max_concurrent <= 0:
            issues.append(f"campaign_max_concurrent must be positive: {self.campaign_max_concurrent}")
        if self.ring_time_sec < 0.0:
            issues.append("ring_time_sec cannot be negative")
        if self.provider_latency_ms < 0.0:
            issues.append("provider_latency_ms cannot be negative")
        return issues


@dataclass(frozen=True)
class PacingCalculationBreakdown:
    """Detailed mathematical breakdown of the turnover formula calculation."""
    expected_freed_agents: float
    total_expected_capacity: float
    pending_answers_in_flight: float
    net_available_capacity: float
    raw_proposed_calls: float
    safety_margin: float            # S_margin (default 0.85)
    latency_factor: float           # F_latency (1.0, 0.75, 0.50)
    abandonment_factor: float       # F_abandon (0.90 or 1.0)
    sample_confidence_factor: float # C_sample (0.65 to 0.98)
    unclamped_proposed_calls: float
    clamped_proposed_calls: int


@dataclass(frozen=True)
class PacingProposal:
    """Structured advisory proposal produced by PredictivePacingEngine."""
    cycle_id: str
    campaign_id: int
    proposed_calls: int
    estimated_answer_count: float
    estimated_available_capacity: float
    estimated_utilization: float
    answer_rate_estimate: float
    limiting_factors: List[str]
    explanation: str
    breakdown: PacingCalculationBreakdown
    telemetry_snapshot: Dict[str, Any]
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    prediction_source: str = "EWMA"
    fallback_reason: Optional[str] = None

    @classmethod
    def create_conservative(
        cls,
        campaign_id: int,
        reason: str,
        telemetry: Optional[PacingTelemetry] = None,
        limiting_factors: Optional[List[str]] = None,
    ) -> "PacingProposal":
        """Generate a safe, zero-call conservative proposal when telemetry is invalid or missing."""
        cycle_id = f"cycle_{uuid.uuid4().hex[:12]}"
        now = datetime.now(timezone.utc)
        zero_breakdown = PacingCalculationBreakdown(
            expected_freed_agents=0.0,
            total_expected_capacity=0.0,
            pending_answers_in_flight=0.0,
            net_available_capacity=0.0,
            raw_proposed_calls=0.0,
            safety_margin=0.85,
            latency_factor=1.0,
            abandonment_factor=1.0,
            sample_confidence_factor=0.65,
            unclamped_proposed_calls=0.0,
            clamped_proposed_calls=0,
        )
        factors = ["CONSERVATIVE_FALLBACK"]
        if limiting_factors:
            factors.extend(limiting_factors)
        else:
            factors.append(reason)

        return cls(
            cycle_id=cycle_id,
            campaign_id=campaign_id,
            proposed_calls=0,
            estimated_answer_count=0.0,
            estimated_available_capacity=0.0,
            estimated_utilization=0.0,
            answer_rate_estimate=telemetry.ewma_answer_rate if telemetry else 0.20,
            limiting_factors=factors,
            explanation=f"Pacing throttled to 0 calls: {reason}",
            breakdown=zero_breakdown,
            telemetry_snapshot={"reason": reason, "raw_telemetry": str(telemetry)} if telemetry else {"reason": reason},
            created_at=now,
        )
