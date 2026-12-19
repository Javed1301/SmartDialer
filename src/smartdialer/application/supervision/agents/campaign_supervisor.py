"""CampaignSupervisorAgent monitoring overall campaign operational health."""
from datetime import datetime, timezone
from typing import Any, Dict, List
import uuid

from smartdialer.application.supervision.base import ISupervisoryAgent
from smartdialer.application.supervision.models import (
    SupervisoryResult,
    SupervisoryStatus,
    Finding,
    Recommendation,
)
from smartdialer.application.supervision.alerts.models import AlertSeverity
from smartdialer.application.supervision.telemetry import TelemetrySnapshot


class CampaignSupervisorAgent(ISupervisoryAgent):
    """
    Supervises campaign-level health, agent capacity utilization, and call flow throughput.
    Advisory only: never pauses, resumes, or mutates campaign or agent state.
    """

    @property
    def agent_name(self) -> str:
        return "CampaignSupervisorAgent"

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

        if not telemetry.is_complete:
            findings.append(
                Finding(
                    code="INCOMPLETE_TELEMETRY",
                    title="Telemetry Snapshot Incomplete",
                    description=f"Campaign evaluation is running with missing telemetry fields: {telemetry.missing_fields}",
                    severity=AlertSeverity.WARNING,
                    evidence={"missing_fields": telemetry.missing_fields},
                    is_actionable=True,
                )
            )
            overall_status = SupervisoryStatus.INCOMPLETE

        camp = telemetry.campaign
        agents = telemetry.agents
        calls = telemetry.calls

        if camp:
            # Check 1: Active campaign with zero eligible agents
            if camp.status == "ACTIVE" and agents.available_count == 0 and agents.connected_count == 0:
                severity = AlertSeverity.HIGH if agents.total_count == 0 else AlertSeverity.WARNING
                findings.append(
                    Finding(
                        code="ACTIVE_CAMPAIGN_NO_ELIGIBLE_AGENTS",
                        title="Active Campaign Has Zero Eligible Agents",
                        description=(
                            f"Campaign '{camp.name}' (id={camp.campaign_id}) is ACTIVE but has 0 available and "
                            f"0 connected agents (total assigned agents: {agents.total_count}). Dialing cannot proceed."
                        ),
                        severity=severity,
                        evidence={
                            "campaign_status": camp.status,
                            "available_agents": agents.available_count,
                            "connected_agents": agents.connected_count,
                            "total_agents": agents.total_count,
                            "paused_agents": agents.paused_count,
                            "offline_agents": agents.offline_count,
                        },
                    )
                )
                recommendations.append(
                    Recommendation(
                        recommendation_id=f"rec_{uuid.uuid4().hex[:8]}",
                        finding_code="ACTIVE_CAMPAIGN_NO_ELIGIBLE_AGENTS",
                        title="Assign or Unpause Agents for Active Campaign",
                        rationale="Campaign is active but starved of agent capacity, blocking dialing progression.",
                        suggested_next_step="Inspect workforce schedules and assign idle agents to this campaign.",
                        severity=severity,
                    )
                )
                if overall_status == SupervisoryStatus.HEALTHY:
                    overall_status = SupervisoryStatus.DEGRADED

            # Check 2: Abnormal queue growth or stalled campaign throughput
            if calls.queued_count > 0 and calls.active_calls_count == 0 and camp.status == "ACTIVE":
                if agents.available_count > 0:
                    findings.append(
                        Finding(
                            code="STALLED_CAMPAIGN_THROUGHPUT",
                            title="Campaign Throughput Stalled Despite Available Agents",
                            description=(
                                f"Campaign has {calls.queued_count} queued borrower(s) and {agents.available_count} "
                                f"available agent(s), but 0 active calls are currently in flight."
                            ),
                            severity=AlertSeverity.HIGH,
                            evidence={
                                "queued_calls": calls.queued_count,
                                "available_agents": agents.available_count,
                                "active_calls": calls.active_calls_count,
                            },
                        )
                    )
                    recommendations.append(
                        Recommendation(
                            recommendation_id=f"rec_{uuid.uuid4().hex[:8]}",
                            finding_code="STALLED_CAMPAIGN_THROUGHPUT",
                            title="Investigate Dialing Dispatch and Allocation Engine",
                            rationale="Capacity exists but call creation is not occurring; check pacing and allocation logs.",
                            suggested_next_step="Check whether SafetyController is rejecting calls or allocator has unreleased locks.",
                            severity=AlertSeverity.HIGH,
                        )
                    )
                    overall_status = SupervisoryStatus.DEGRADED

            # Check 3: Elevated call failure rate
            total_terminal = calls.completed_count + calls.failed_count
            if total_terminal >= 10:
                failure_rate = calls.failed_count / total_terminal
                if failure_rate > 0.50:
                    findings.append(
                        Finding(
                            code="ELEVATED_CALL_FAILURE_RATE",
                            title="Unusually High Call Failure Rate Detected",
                            description=(
                                f"Campaign exhibits a call failure rate of {failure_rate * 100:.1f}% "
                                f"({calls.failed_count} failed out of {total_terminal} terminal calls)."
                            ),
                            severity=AlertSeverity.HIGH,
                            evidence={
                                "failed_calls": calls.failed_count,
                                "completed_calls": calls.completed_count,
                                "failure_rate": failure_rate,
                            },
                        )
                    )
                    recommendations.append(
                        Recommendation(
                            recommendation_id=f"rec_{uuid.uuid4().hex[:8]}",
                            finding_code="ELEVATED_CALL_FAILURE_RATE",
                            title="Audit Telecom Provider Connectivity and Number Formatting",
                            rationale="Abnormal failure rate indicates carrier routing defects or invalid destination numbers.",
                            suggested_next_step="Inspect carrier SIP response codes (e.g. 503 Service Unavailable, 404 Not Found).",
                            severity=AlertSeverity.HIGH,
                        )
                    )
                    overall_status = SupervisoryStatus.DEGRADED

            # Check 4: Paused campaign accumulating pending work
            if camp.status == "PAUSED" and calls.queued_count > 0:
                findings.append(
                    Finding(
                        code="PAUSED_CAMPAIGN_PENDING_QUEUE",
                        title="Paused Campaign Retains Pending Queued Borrowers",
                        description=(
                            f"Campaign '{camp.name}' is PAUSED with {calls.queued_count} queued borrower(s) waiting."
                        ),
                        severity=AlertSeverity.INFO,
                        evidence={"campaign_status": camp.status, "queued_count": calls.queued_count},
                    )
                )

        evidence: Dict[str, Any] = {
            "campaign_id": campaign_id,
            "campaign_status": camp.status if camp else "UNKNOWN",
            "agent_counts": {
                "total": agents.total_count,
                "available": agents.available_count,
                "connected": agents.connected_count,
                "quarantined": agents.quarantined_count,
            },
            "call_counts": {
                "queued": calls.queued_count,
                "active": calls.active_calls_count,
                "completed": calls.completed_count,
                "failed": calls.failed_count,
            },
        }

        confidence = 1.0 if telemetry.is_complete else 0.60

        return SupervisoryResult(
            agent_name=self.agent_name,
            campaign_id=campaign_id,
            evaluated_at=now,
            status=overall_status,
            findings=findings,
            evidence=evidence,
            recommendations=recommendations,
            confidence=confidence,
            correlation_id=correlation_id,
            is_telemetry_complete=telemetry.is_complete,
        )
