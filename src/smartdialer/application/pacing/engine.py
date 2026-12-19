"""Predictive Pacing Engine implementing the turnover formula and EWMA-based capacity estimation."""
from datetime import datetime, timezone
import math
from typing import Optional, List, Dict, Any
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from smartdialer.application.pacing.models import (
    PacingTelemetry,
    PacingCalculationBreakdown,
    PacingProposal,
)
from smartdialer.domain.models.pacing_decision import PacingDecisionRecord


class PredictivePacingEngine:
    """
    Deterministic predictive pacing engine calculating optimal dialing velocity.
    
    Invariants:
    1. Zero Dispatch Capability: Strictly advisory; cannot invoke telecom providers or CallAllocator.
    2. Deterministic & Explainable: Produces identical proposals for identical telemetry inputs.
    3. Turnover-Based Smoothing: Accounts for expected agent release during ring latency.
    4. Conservative Under Uncertainty: Clamps or returns 0 on missing, stale, or degraded telemetry.
    """

    def __init__(
        self,
        safety_margin: float = 0.85,
        turnover_haircut: float = 0.75,
        default_ring_time_sec: float = 25.0,
        overdial_cap_multiplier: Optional[float] = None,
    ):
        self.safety_margin = safety_margin
        self.turnover_haircut = turnover_haircut
        self.default_ring_time_sec = default_ring_time_sec
        self.overdial_cap_multiplier = overdial_cap_multiplier

    def calculate_proposal(self, telemetry: PacingTelemetry) -> PacingProposal:
        """
        Evaluate live campaign telemetry and return a structured PacingProposal.
        
        Args:
            telemetry: PacingTelemetry snapshot.
            
        Returns:
            Structured PacingProposal.
        """
        validation_issues = telemetry.validate()
        if validation_issues:
            return PacingProposal.create_conservative(
                campaign_id=telemetry.campaign_id,
                reason=f"Invalid telemetry: {', '.join(validation_issues)}",
                telemetry=telemetry,
            )

        limiting_factors: List[str] = []

        # Check provider circuit breaker and error rate
        circuit = telemetry.circuit_state.upper()
        if circuit in ("OPEN", "HALF_OPEN"):
            limiting_tag = f"CIRCUIT_{circuit}"
            return PacingProposal.create_conservative(
                campaign_id=telemetry.campaign_id,
                reason=f"Provider circuit breaker is {circuit}; predictive dialing suspended",
                telemetry=telemetry,
                limiting_factors=[limiting_tag],
            )

        if telemetry.provider_error_rate > 0.25:
            return PacingProposal.create_conservative(
                campaign_id=telemetry.campaign_id,
                reason=f"Carrier error rate ({telemetry.provider_error_rate:.1%}) > 25% threshold",
                telemetry=telemetry,
                limiting_factors=["PROVIDER_ERROR_HIGH"],
            )

        if telemetry.available_agents <= 0:
            return PacingProposal.create_conservative(
                campaign_id=telemetry.campaign_id,
                reason="No agents currently available in campaign",
                telemetry=telemetry,
                limiting_factors=["ZERO_AVAILABLE_AGENTS"],
            )

        # Step 2: Agent Turnover Estimation
        # Expected Freed = min(Ac, Ac * (T_ring / T_talk) * haircut)
        ring_time = telemetry.ring_time_sec if telemetry.ring_time_sec is not None else self.default_ring_time_sec
        talk_time = max(1.0, telemetry.ewma_talk_time_sec)
        raw_freed = telemetry.connected_agents * (ring_time / talk_time) * self.turnover_haircut
        # Physical Invariant: An agent can only be freed once during T_ring; expected freed cannot exceed Ac
        expected_freed = min(float(telemetry.connected_agents), max(0.0, raw_freed))

        # Step 3: Net Available Capacity
        total_capacity = telemetry.available_agents + expected_freed
        pending_answers = (telemetry.ringing_calls + telemetry.initiated_calls) * telemetry.ewma_answer_rate
        net_capacity = max(0.0, total_capacity - pending_answers)

        # Step 4: Raw Proposed Calls
        ans_rate = max(0.01, telemetry.ewma_answer_rate)
        raw_proposed = net_capacity / ans_rate

        # Step 5: Safety, Latency, and Confidence Factors
        # Latency factor
        if telemetry.provider_latency_ms <= 500.0:
            f_latency = 1.0
        elif telemetry.provider_latency_ms <= 1000.0:
            f_latency = 0.75
            limiting_factors.append("PROVIDER_LATENCY_MODERATE")
        else:
            f_latency = 0.50
            limiting_factors.append("PROVIDER_LATENCY_HIGH")

        # Abandonment target factor
        if telemetry.target_abandonment_rate <= 0.03:
            f_abandon = 0.90
        else:
            f_abandon = 1.0

        # Sample confidence factor
        samples = telemetry.sample_count
        if samples < 10:
            c_sample = 0.65
            limiting_factors.append("LOW_HISTORICAL_SAMPLES")
        elif samples < 50:
            c_sample = 0.80
        elif samples < 200:
            c_sample = 0.90
        else:
            c_sample = 0.98

        unclamped_proposed = raw_proposed * self.safety_margin * f_latency * f_abandon * c_sample
        proposed = int(math.floor(unclamped_proposed))

        # Optional engine-level overdial cap if configured
        if self.overdial_cap_multiplier is not None:
            overdial_cap = int(math.floor(telemetry.available_agents * self.overdial_cap_multiplier))
            if proposed > overdial_cap:
                proposed = overdial_cap
                limiting_factors.append("OVERDIAL_MULTIPLIER_CAP")

        # Campaign Headroom Limit: proposed <= M_campaign - (Cr + Ac + A_init)
        in_flight_or_active = telemetry.ringing_calls + telemetry.connected_agents + telemetry.initiated_calls
        headroom = max(0, telemetry.campaign_max_concurrent - in_flight_or_active)
        if proposed > headroom:
            proposed = headroom
            limiting_factors.append("CAMPAIGN_CONCURRENCY_LIMIT")

        proposed = max(0, proposed)

        breakdown = PacingCalculationBreakdown(
            expected_freed_agents=round(expected_freed, 4),
            total_expected_capacity=round(total_capacity, 4),
            pending_answers_in_flight=round(pending_answers, 4),
            net_available_capacity=round(net_capacity, 4),
            raw_proposed_calls=round(raw_proposed, 4),
            safety_margin=self.safety_margin,
            latency_factor=f_latency,
            abandonment_factor=f_abandon,
            sample_confidence_factor=c_sample,
            unclamped_proposed_calls=round(unclamped_proposed, 4),
            clamped_proposed_calls=proposed,
        )

        estimated_answers = round(proposed * ans_rate, 2)
        estimated_utilization = round(
            min(1.0, (telemetry.connected_agents + estimated_answers) / max(1, telemetry.available_agents + telemetry.connected_agents)),
            4
        )

        explanation = (
            f"Paced {proposed} calls (Raw:{raw_proposed:.1f}, NetCap:{net_capacity:.1f}, "
            f"AnsRate:{ans_rate:.1%}, Conf:{c_sample:.2f}, LatFactor:{f_latency:.2f}, "
            f"Margin:{self.safety_margin:.2f}"
            + (f", Limits:[{', '.join(limiting_factors)}]" if limiting_factors else "")
            + ")"
        )

        cycle_id = f"cycle_{uuid.uuid4().hex[:12]}"
        now = datetime.now(timezone.utc)

        return PacingProposal(
            cycle_id=cycle_id,
            campaign_id=telemetry.campaign_id,
            proposed_calls=proposed,
            estimated_answer_count=estimated_answers,
            estimated_available_capacity=round(net_capacity, 2),
            estimated_utilization=estimated_utilization,
            answer_rate_estimate=ans_rate,
            limiting_factors=limiting_factors,
            explanation=explanation,
            breakdown=breakdown,
            telemetry_snapshot={
                "available_agents": telemetry.available_agents,
                "connected_agents": telemetry.connected_agents,
                "ringing_calls": telemetry.ringing_calls,
                "initiated_calls": telemetry.initiated_calls,
                "ewma_answer_rate": round(telemetry.ewma_answer_rate, 4),
                "ewma_talk_time_sec": round(telemetry.ewma_talk_time_sec, 2),
                "provider_latency_ms": telemetry.provider_latency_ms,
                "circuit_state": telemetry.circuit_state,
                "sample_count": telemetry.sample_count,
            },
            created_at=now,
        )

    async def persist_pacing_decision(
        self,
        session: AsyncSession,
        proposal: PacingProposal,
    ) -> PacingDecisionRecord:
        """Persist structured PacingDecisionRecord in a short database transaction."""
        record = PacingDecisionRecord(
            campaign_id=proposal.campaign_id,
            proposed_calls=proposal.proposed_calls,
            available_agents=int(proposal.telemetry_snapshot.get("available_agents", 0)),
            active_calls=int(proposal.telemetry_snapshot.get("connected_agents", 0)),
            ewma_answer_rate=float(proposal.answer_rate_estimate),
            ewma_talk_time=float(proposal.telemetry_snapshot.get("ewma_talk_time_sec", 120.0)),
            created_at=proposal.created_at,
        )
        session.add(record)
        await session.flush()
        return record
