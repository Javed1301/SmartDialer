"""SafetyAuditAgent independently monitoring safety invariants and detecting violations."""
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List

from smartdialer.application.supervision.alerts.models import AlertSeverity
from smartdialer.application.supervision.base import ISupervisoryAgent
from smartdialer.application.supervision.models import (
    Finding,
    Recommendation,
    SupervisoryResult,
    SupervisoryStatus,
)
from smartdialer.application.supervision.telemetry import TelemetrySnapshot


class SafetyAuditAgent(ISupervisoryAgent):
    """
    Independently audits Safety Controller decisions and runtime invariant compliance.
    STRICTLY NON-OPERATIONAL:
    - Never changes Safety Controller decisions.
    - Never clears quarantines or authorizes call batches.
    - Never declares the system safe when telemetry is incomplete.
    """

    @property
    def agent_name(self) -> str:
        return "SafetyAuditAgent"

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

        # Check Telemetry Completeness Gate: Cannot declare safe on incomplete telemetry
        if not telemetry.is_complete:
            findings.append(
                Finding(
                    code="INCOMPLETE_SAFETY_AUDIT_TELEMETRY",
                    title="Safety Invariant Audit Telemetry Incomplete",
                    description=(
                        f"Safety audit cannot verify system invariants because telemetry snapshot is incomplete. "
                        f"Missing fields: {telemetry.missing_fields}."
                    ),
                    severity=AlertSeverity.HIGH,
                    evidence={"missing_fields": telemetry.missing_fields},
                )
            )
            overall_status = SupervisoryStatus.INCOMPLETE

        camp = telemetry.campaign
        agents = telemetry.agents
        calls = telemetry.calls
        safety = telemetry.safety

        # 1. Audit Overdial Concurrency Ceiling Invariant
        if camp and camp.max_concurrent_calls > 0:
            if calls.active_calls_count > camp.max_concurrent_calls:
                excess = calls.active_calls_count - camp.max_concurrent_calls
                findings.append(
                    Finding(
                        code="OVERDIAL_CEILING_VIOLATION",
                        title="Campaign Active Call Concurrency Exceeds Configured Ceiling",
                        description=(
                            f"Active call concurrency ({calls.active_calls_count}) exceeds campaign "
                            f"max_concurrent_calls ({camp.max_concurrent_calls}) by {excess} call(s)."
                        ),
                        severity=AlertSeverity.CRITICAL,
                        evidence={
                            "active_calls": calls.active_calls_count,
                            "max_concurrent_calls": camp.max_concurrent_calls,
                            "excess_calls": excess,
                            "campaign_id": camp.campaign_id,
                        },
                    )
                )
                recommendations.append(
                    Recommendation(
                        recommendation_id=f"rec_overdial_{uuid.uuid4().hex[:6]}",
                        finding_code="OVERDIAL_CEILING_VIOLATION",
                        title="Halt New Dialing Proposals and Audit Allocation Leases",
                        rationale="Active calls exceeded campaign ceiling, risking severe abandonment spike.",
                        suggested_next_step="Inspect SafetyController overdial ceiling enforcement and active call FSM count.",
                        severity=AlertSeverity.CRITICAL,
                    )
                )
                overall_status = SupervisoryStatus.CRITICAL

        # 2. Audit Stale Agent Heartbeats
        if agents.stale_heartbeat_count > 0:
            findings.append(
                Finding(
                    code="EXCESSIVE_STALE_HEARTBEATS",
                    title="Available Agents with Stale Heartbeats Detected",
                    description=(
                        f"There are {agents.stale_heartbeat_count} agent(s) marked AVAILABLE whose "
                        f"heartbeat has lapsed (> 45s). These agents must be excluded from dialing capacity."
                    ),
                    severity=AlertSeverity.HIGH,
                    evidence={
                        "stale_heartbeat_count": agents.stale_heartbeat_count,
                        "available_agents": agents.available_count,
                    },
                )
            )
            recommendations.append(
                Recommendation(
                    recommendation_id=f"rec_stale_{uuid.uuid4().hex[:6]}",
                    finding_code="EXCESSIVE_STALE_HEARTBEATS",
                    title="Audit Frontend Heartbeat Service and Transition Ghost Agents to OFFLINE",
                    rationale="Allocating calls to disconnected agents causes abandoned calls upon borrower answer.",
                    suggested_next_step="Verify frontend websocket/heartbeat ping interval and daemon reaper execution.",
                    severity=AlertSeverity.HIGH,
                )
            )
            if overall_status != SupervisoryStatus.CRITICAL:
                overall_status = SupervisoryStatus.DEGRADED

        # 3. Audit Downstream Respect of Safety Controller Rejections
        # If safety controller issued REJECT or approved 0 calls, verify that initiated/queued calls did not jump
        if safety.latest_decision == "REJECT" and safety.latest_approved_calls == 0:
            # Audit that pacing did not bypass the safety controller
            if calls.initiated_count > 0 and calls.active_calls_count > camp.max_concurrent_calls if camp else False:
                findings.append(
                    Finding(
                        code="SAFETY_REJECTION_BYPASS_DETECTED",
                        title="Potential Bypass of Safety Controller Rejection",
                        description=(
                            f"SafetyController rejected the latest proposal ({safety.latest_reason}), "
                            f"yet new initiated calls were observed in runtime telemetry."
                        ),
                        severity=AlertSeverity.CRITICAL,
                        evidence={
                            "safety_decision": safety.latest_decision,
                            "approved_calls": safety.latest_approved_calls,
                            "initiated_calls": calls.initiated_count,
                        },
                    )
                )
                overall_status = SupervisoryStatus.CRITICAL

        # 4. Audit Inconsistent Occupancy (e.g. answered calls with no agent assigned)
        if calls.answered_count > 0 and agents.connected_count == 0 and agents.dialing_count == 0:
            findings.append(
                Finding(
                    code="ORPHAN_CONNECTED_CALL_INVARIANT_VIOLATION",
                    title="Answered Calls Observed with Zero Connected Agents",
                    description=(
                        f"There are {calls.answered_count} answered call(s), but agent telemetry shows 0 connected "
                        f"and 0 dialing agents. This represents an orphan call condition."
                    ),
                    severity=AlertSeverity.CRITICAL,
                    evidence={
                        "answered_calls": calls.answered_count,
                        "connected_agents": agents.connected_count,
                        "dialing_agents": agents.dialing_count,
                    },
                )
            )
            recommendations.append(
                Recommendation(
                    recommendation_id=f"rec_orphan_{uuid.uuid4().hex[:6]}",
                    finding_code="ORPHAN_CONNECTED_CALL_INVARIANT_VIOLATION",
                    title="Immediate Investigation of Bridge Allocation Service",
                    rationale="Connected borrower without agent audio bridge is an active abandonment event.",
                    suggested_next_step="Inspect CallAllocator and bridge lease logs for dropped agent allocations.",
                    severity=AlertSeverity.CRITICAL,
                )
            )
            overall_status = SupervisoryStatus.CRITICAL

        evidence: Dict[str, Any] = {
            "invariants_audited": [
                "OVERDIAL_CEILING_CHECK",
                "STALE_HEARTBEAT_EXCLUSION",
                "SAFETY_REJECTION_COMPLIANCE",
                "ORPHAN_CALL_OCCUPANCY",
            ],
            "metrics": {
                "active_calls": calls.active_calls_count,
                "max_concurrent": camp.max_concurrent_calls if camp else None,
                "stale_heartbeats": agents.stale_heartbeat_count,
                "latest_safety_decision": safety.latest_decision,
                "approved_calls": safety.latest_approved_calls,
                "quarantined_agents": agents.quarantined_count,
            },
        }

        confidence = 1.0 if telemetry.is_complete else 0.50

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
