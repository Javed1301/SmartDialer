"""Deterministic explainability generator for unresolved reconciliation cases."""
from typing import Any, Dict

from smartdialer.application.supervision.telemetry import UnresolvedCaseSnapshot


class ReconciliationExplainer:
    """
    Deterministic explainability engine clarifying why a call or associated agent
    remains in quarantine or unresolved reconciliation status.
    Identifies exact missing evidence and suggests prioritized investigation steps.
    """

    @classmethod
    def explain_unresolved_case(cls, case: UnresolvedCaseSnapshot) -> Dict[str, Any]:
        """Explain why a specific call requires reconciliation and missing evidence."""
        missing_evidence = []
        action_step = "Inspect carrier raw logs and query provider status API."

        if case.call_status == "RECONCILIATION_ESCALATED":
            missing_evidence.append(
                "Contradictory carrier webhooks detected (e.g. late ANSWERED event arrived after ambiguous termination)."
            )
            action_step = (
                "Authoritative human review required: verify carrier CDR record before manual disposition."
            )
        elif case.call_status == "RECONCILIATION_REQUIRED":
            missing_evidence.append(
                "Ambiguous completion webhook received lacking talk duration or definitive failure code."
            )
            action_step = "Execute provider status query; check if carrier billed for connected audio."
        elif case.call_status == "SUBMISSION_UNKNOWN":
            missing_evidence.append(
                "Outbox HTTP dispatch timed out; carrier submission outcome unconfirmed."
            )
            action_step = "Query provider call inquiry endpoint with idempotency key before re-dialing."
        elif case.call_status == "CANCEL_REQUESTED":
            missing_evidence.append(
                "Cancel signal was dispatched to carrier; awaiting terminal confirmation event."
            )
            action_step = "Wait for carrier CANCELLED webhook or poll provider CDR."

        if case.agent_status == "AGENT_OCCUPANCY_UNKNOWN":
            missing_evidence.append(
                f"Assigned agent (id={case.agent_id}) quarantined to prevent premature assignment."
            )

        narrative = (
            f"Call {case.call_id} on provider '{case.provider_name}' has been in '{case.call_status}' "
            f"for {case.age_seconds:.1f}s. Missing evidence: " + " ".join(missing_evidence)
        )

        return {
            "call_id": case.call_id,
            "provider_name": case.provider_name,
            "call_status": case.call_status,
            "agent_id": case.agent_id,
            "agent_status": case.agent_status,
            "borrower_id": case.borrower_id,
            "borrower_status": case.borrower_status,
            "age_seconds": case.age_seconds,
            "failure_reason": case.failure_reason,
            "is_escalated": case.is_escalated,
            "missing_evidence": missing_evidence,
            "recommended_investigation_step": action_step,
            "narrative": narrative,
        }
