"""ReconciliationAgent supervising unresolved calls and quarantine workloads."""
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List

from smartdialer.application.supervision.alerts.models import AlertSeverity
from smartdialer.application.supervision.base import ISupervisoryAgent
from smartdialer.application.supervision.explainability.reconciliation_explainer import (
    ReconciliationExplainer,
)
from smartdialer.application.supervision.models import (
    Finding,
    Recommendation,
    SupervisoryResult,
    SupervisoryStatus,
)
from smartdialer.application.supervision.telemetry import TelemetrySnapshot


class ReconciliationAgent(ISupervisoryAgent):
    """
    Supervises unresolved calls, quarantined agents, and borrowers under reconciliation.
    STRICTLY READ-ONLY:
    - Never marks calls CANCELLED or COMPLETED.
    - Never marks agents AVAILABLE or releases quarantined resources.
    - Never triggers reconciliation mutations or executes provider lookups.
    """

    @property
    def agent_name(self) -> str:
        return "ReconciliationAgent"

    async def evaluate(
        self,
        telemetry: TelemetrySnapshot,
        correlation_id: str,
    ) -> SupervisoryResult:
        findings: List[Finding] = []
        recommendations: List[Recommendation] = []
        now = datetime.now(timezone.utc)
        overall_status = SupervisoryStatus.HEALTHY
        campaign_id = telemetry.campaign.campaign_id if telemetry.campaign else None

        recon = telemetry.reconciliation

        # 1. Inspect Escalated Reconciliation Cases (highest priority)
        escalated_cases = [c for c in recon.unresolved_cases if c.is_escalated]
        if escalated_cases:
            findings.append(
                Finding(
                    code="RECONCILIATION_ESCALATED_CASES_PRESENT",
                    title="Contradictory Carrier Events Escalated for Human Review",
                    description=(
                        f"There are {len(escalated_cases)} call(s) in RECONCILIATION_ESCALATED status. "
                        f"Contradictory carrier webhooks (e.g. late ANSWERED after ambiguous completion) "
                        f"require authoritative human operational investigation."
                    ),
                    severity=AlertSeverity.CRITICAL,
                    evidence={
                        "escalated_count": len(escalated_cases),
                        "call_ids": [c.call_id for c in escalated_cases[:10]],
                    },
                )
            )
            for c in escalated_cases[:5]:
                explanation = ReconciliationExplainer.explain_unresolved_case(c)
                recommendations.append(
                    Recommendation(
                        recommendation_id=f"rec_esc_{c.call_id}_{uuid.uuid4().hex[:6]}",
                        finding_code="RECONCILIATION_ESCALATED_CASES_PRESENT",
                        title=f"Manual Investigation Required for Escalated Call {c.call_id}",
                        rationale=f"Contradictory carrier evidence: {c.failure_reason or 'Ambiguous sequence'}.",
                        suggested_next_step=explanation["recommended_investigation_step"],
                        severity=AlertSeverity.CRITICAL,
                    )
                )
            overall_status = SupervisoryStatus.CRITICAL

        # 2. Inspect Reconciliation Backlog Volume and Old Records
        if recon.unresolved_count > 0:
            oldest_age = recon.oldest_unresolved_seconds
            is_old = oldest_age > 300.0  # > 5 minutes
            sev = AlertSeverity.HIGH if is_old or recon.unresolved_count >= 10 else AlertSeverity.WARNING

            findings.append(
                Finding(
                    code="RECONCILIATION_BACKLOG",
                    title="Active Reconciliation Queue Backlog Detected",
                    description=(
                        f"There are {recon.unresolved_count} unresolved call(s) awaiting reconciliation. "
                        f"Oldest unresolved call age is {oldest_age:.1f}s. "
                        f"Quarantined agents: {recon.quarantined_agents_count}, "
                        f"Borrowers under reconciliation: {recon.under_reconciliation_borrowers_count}."
                    ),
                    severity=sev,
                    evidence={
                        "unresolved_count": recon.unresolved_count,
                        "oldest_age_seconds": oldest_age,
                        "quarantined_agents": recon.quarantined_agents_count,
                        "under_reconciliation_borrowers": recon.under_reconciliation_borrowers_count,
                    },
                )
            )

            recommendations.append(
                Recommendation(
                    recommendation_id=f"rec_{uuid.uuid4().hex[:8]}",
                    finding_code="RECONCILIATION_BACKLOG",
                    title="Monitor RecoveryService Sweep Progress",
                    rationale="Old unresolved calls keep agent leases locked to prevent premature over-dialing.",
                    suggested_next_step="Confirm RecoveryService background daemon is running without CAS fence failures.",
                    severity=sev,
                )
            )

            if overall_status == SupervisoryStatus.HEALTHY:
                overall_status = SupervisoryStatus.DEGRADED if sev == AlertSeverity.HIGH else SupervisoryStatus.WARNING

        # 3. Detect Inconsistent Occupancy Between Call, Agent, and Borrower
        for c in recon.unresolved_cases:
            if c.call_status in ("RECONCILIATION_REQUIRED", "RECONCILIATION_ESCALATED"):
                if c.agent_id is not None and c.agent_status == "AVAILABLE":
                    # Anomaly: Call is in reconciliation, but assigned agent was marked AVAILABLE prematurely!
                    findings.append(
                        Finding(
                            code="PREMATURE_AGENT_RELEASE_ANOMALY",
                            title=f"Potential Premature Agent Release on Unresolved Call {c.call_id}",
                            description=(
                                f"Call {c.call_id} is in status '{c.call_status}', but assigned agent {c.agent_id} "
                                f"has status '{c.agent_status}' instead of 'AGENT_OCCUPANCY_UNKNOWN'."
                            ),
                            severity=AlertSeverity.CRITICAL,
                            evidence={
                                "call_id": c.call_id,
                                "agent_id": c.agent_id,
                                "agent_status": c.agent_status,
                                "call_status": c.call_status,
                            },
                        )
                    )
                    overall_status = SupervisoryStatus.CRITICAL

        # 4. Generate Prioritized Case Summaries
        prioritized_cases = sorted(
            [ReconciliationExplainer.explain_unresolved_case(c) for c in recon.unresolved_cases],
            key=lambda x: (not x["is_escalated"], -x["age_seconds"]),
        )

        evidence: Dict[str, Any] = {
            "unresolved_count": recon.unresolved_count,
            "oldest_unresolved_seconds": recon.oldest_unresolved_seconds,
            "quarantined_agents_count": recon.quarantined_agents_count,
            "under_reconciliation_borrowers_count": recon.under_reconciliation_borrowers_count,
            "prioritized_cases_summary": prioritized_cases[:10],
        }

        return SupervisoryResult(
            agent_name=self.agent_name,
            campaign_id=campaign_id,
            evaluated_at=now,
            status=overall_status,
            findings=findings,
            evidence=evidence,
            recommendations=recommendations,
            confidence=1.0 if telemetry.is_complete else 0.75,
            correlation_id=correlation_id,
            is_telemetry_complete=telemetry.is_complete,
        )
