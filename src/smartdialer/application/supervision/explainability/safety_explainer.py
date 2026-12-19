"""Deterministic explainability generator for safety authorization decisions."""
from typing import Any, Dict, Union

from smartdialer.application.safety.models import SafetyDecisionResult
from smartdialer.domain.models.safety_decision import SafetyDecisionRecord


class SafetyExplainer:
    """
    Deterministic explainability engine converting Safety Controller decisions
    into verifiable, human-readable explanations traceable to persistent audit records.
    Reflects the persisted decision without recomputing alternative outcomes.
    """

    @classmethod
    def explain_decision(
        cls,
        decision_record: Union[SafetyDecisionResult, SafetyDecisionRecord],
    ) -> Dict[str, Any]:
        """
        Produce a human-readable explanation of an authoritative safety decision.
        """
        if isinstance(decision_record, SafetyDecisionResult):
            requested = decision_record.requested_calls
            approved = decision_record.approved_calls
            decision_type = decision_record.decision.value if hasattr(decision_record.decision, "value") else str(decision_record.decision)
            reason = decision_record.reason
            reason_code = decision_record.reason_code
            metrics = decision_record.metrics_snapshot or {}
        else:
            requested = decision_record.requested_calls
            approved = decision_record.approved_calls
            decision_type = decision_record.decision
            reason = decision_record.reason
            reason_code = decision_record.decision
            metrics = {}

        # Synthesize clear narrative
        if decision_type == "APPROVE":
            narrative = (
                f"Full proposal approved: all {approved} requested call(s) authorized. "
                f"Sufficient eligible idle capacity confirmed with 0 safety invariant violations."
            )
        elif decision_type == "REDUCE":
            narrative = (
                f"Proposal reduced from {requested} to {approved} call(s). "
                f"Authorized batch bounded to protect concurrency ceilings or available agent capacity ({reason})."
            )
        elif decision_type == "REJECT":
            narrative = (
                f"Proposal rejected: 0 calls authorized. "
                f"Safety invariant triggered refusal: {reason}."
            )
        elif decision_type == "PROGRESSIVE_FALLBACK":
            narrative = (
                f"Operating in progressive fallback mode: authorized {approved} call(s) (1:1 with available agents). "
                f"Predictive turnover suppressed due to telemetry instability or circuit degraded state: {reason}."
            )
        else:
            narrative = f"Safety decision evaluated as {decision_type}: {reason}."

        return {
            "decision": decision_type,
            "requested_calls": requested,
            "approved_calls": approved,
            "is_authorized": approved > 0,
            "reason": reason,
            "reason_code": reason_code,
            "narrative": narrative,
            "metrics_snapshot": metrics,
        }
