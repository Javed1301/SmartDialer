"""Deterministic explainability generator for predictive pacing decisions."""
from typing import Any, Dict, Optional

from smartdialer.application.pacing.models import PacingCalculationBreakdown, PacingProposal


class PacingExplainer:
    """
    Deterministic explainability engine converting pacing calculations and proposals
    into structured, human-readable explanations with mathematical fidelity.
    Never invents numbers; strictly traces to source calculation breakdown records.
    """

    @classmethod
    def explain_breakdown(
        cls,
        breakdown: PacingCalculationBreakdown,
        proposal: Optional[PacingProposal] = None,
        ewma_answer_rate: float = 0.20,
        ewma_talk_time: float = 120.0,
    ) -> Dict[str, Any]:
        """
        Produce a human-readable, verifiable explanation of the pacing calculation breakdown.
        """
        proposed_calls = proposal.proposed_calls if proposal else breakdown.clamped_proposed_calls
        factors_applied = []

        if breakdown.safety_margin < 1.0:
            factors_applied.append(f"Safety margin discounted capacity to {breakdown.safety_margin * 100:.1f}%.")
        if breakdown.latency_factor < 1.0:
            factors_applied.append(f"Carrier setup latency applied penalty factor {breakdown.latency_factor:.2f}.")
        if breakdown.abandonment_factor < 1.0:
            factors_applied.append(f"Elevated abandonment risk applied factor {breakdown.abandonment_factor:.2f}.")
        if breakdown.sample_confidence_factor < 1.0:
            factors_applied.append(
                f"Sample size uncertainty scaled proposal by confidence factor {breakdown.sample_confidence_factor:.2f}."
            )

        summary = (
            f"Predictive pacing proposed {proposed_calls} call(s). "
            f"Expected freed capacity: {breakdown.expected_freed_agents:.2f} agents; "
            f"Net available capacity: {breakdown.net_available_capacity:.2f} agents; "
            f"Raw proposed before safety dampening: {breakdown.raw_proposed_calls:.2f} calls."
        )

        return {
            "proposed_calls": proposed_calls,
            "summary": summary,
            "components": {
                "expected_freed_agents": breakdown.expected_freed_agents,
                "total_expected_capacity": breakdown.total_expected_capacity,
                "pending_answers_in_flight": breakdown.pending_answers_in_flight,
                "net_available_capacity": breakdown.net_available_capacity,
                "raw_proposed_calls": breakdown.raw_proposed_calls,
                "safety_margin": breakdown.safety_margin,
                "latency_factor": breakdown.latency_factor,
                "abandonment_factor": breakdown.abandonment_factor,
                "sample_confidence_factor": breakdown.sample_confidence_factor,
                "unclamped_proposed_calls": breakdown.unclamped_proposed_calls,
                "clamped_proposed_calls": breakdown.clamped_proposed_calls,
                "ewma_answer_rate": ewma_answer_rate,
                "ewma_talk_time_sec": ewma_talk_time,
            },
            "limiting_factors": proposal.limiting_factors if proposal else factors_applied,
            "narrative": " ".join(factors_applied) if factors_applied else "Pacing operated under nominal conditions.",
        }

    @classmethod
    def explain_proposal(cls, proposal: PacingProposal) -> Dict[str, Any]:
        """Explain an advisory proposal directly from its persisted record."""
        return cls.explain_breakdown(
            breakdown=proposal.breakdown,
            proposal=proposal,
            ewma_answer_rate=proposal.answer_rate_estimate,
        )
