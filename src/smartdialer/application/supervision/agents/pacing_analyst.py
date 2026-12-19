"""PacingAnalystAgent explaining pacing decisions and detecting suspicious pacing telemetry."""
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
from smartdialer.application.supervision.explainability.safety_explainer import SafetyExplainer


class PacingAnalystAgent(ISupervisoryAgent):
    """
    Supervises and explains Predictive Pacing Engine behavior without calculating
    or independently authorizing production call batches.
    """

    @property
    def agent_name(self) -> str:
        return "PacingAnalystAgent"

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

        pacing = telemetry.pacing
        safety = telemetry.safety

        # 1. Check Repeated Zero-Call Proposals
        if pacing.consecutive_zero_proposals >= 3 and telemetry.agents.available_count > 0:
            findings.append(
                Finding(
                    code="REPEATED_ZERO_CALL_PROPOSALS",
                    title="Pacing Engine Repeatedly Proposing Zero Calls",
                    description=(
                        f"Predictive pacing has proposed 0 calls across {pacing.consecutive_zero_proposals} consecutive cycles "
                        f"even though {telemetry.agents.available_count} agent(s) are available."
                    ),
                    severity=AlertSeverity.WARNING,
                    evidence={
                        "consecutive_zero_proposals": pacing.consecutive_zero_proposals,
                        "available_agents": telemetry.agents.available_count,
                        "latest_proposed_calls": pacing.latest_proposed_calls,
                    },
                )
            )
            recommendations.append(
                Recommendation(
                    recommendation_id=f"rec_{uuid.uuid4().hex[:8]}",
                    finding_code="REPEATED_ZERO_CALL_PROPOSALS",
                    title="Inspect Pacing In-Flight Pending Answer Dampening",
                    rationale="High volume of initiated/ringing calls relative to expected capacity will repeatedly suppress proposals.",
                    suggested_next_step="Inspect carrier webhook latency to ensure ringing calls are transitioning promptly.",
                    severity=AlertSeverity.WARNING,
                )
            )
            if overall_status == SupervisoryStatus.HEALTHY:
                overall_status = SupervisoryStatus.WARNING

        # 2. Check Sudden Answer Rate Changes
        # If historical answer rate fluctuates drastically from nominal baseline (0.20)
        if pacing.ewma_answer_rate > 0.60 or (pacing.ewma_answer_rate < 0.05 and pacing.sample_count >= 10):
            findings.append(
                Finding(
                    code="SUDDEN_ANSWER_RATE_CHANGE",
                    title="Anomalous EWMA Answer Rate Deviation",
                    description=(
                        f"Smoothed answer rate estimate is {pacing.ewma_answer_rate * 100:.1f}%, "
                        f"representing an extreme operational deviation from standard expectations (0.10 - 0.40)."
                    ),
                    severity=AlertSeverity.WARNING,
                    evidence={
                        "ewma_answer_rate": pacing.ewma_answer_rate,
                        "sample_count": pacing.sample_count,
                    },
                )
            )
            recommendations.append(
                Recommendation(
                    recommendation_id=f"rec_{uuid.uuid4().hex[:8]}",
                    finding_code="SUDDEN_ANSWER_RATE_CHANGE",
                    title="Review Answer Rate Confidence and Target Abandonment Settings",
                    rationale="Large swings in answer rate directly scale proposed batch sizes up or down.",
                    suggested_next_step="Verify if carrier spam flagging or regional network outages are impacting pickup rates.",
                    severity=AlertSeverity.WARNING,
                )
            )

        # 3. Check Abnormal Talk Time Estimates
        if pacing.ewma_talk_time < 15.0 or pacing.ewma_talk_time > 400.0:
            findings.append(
                Finding(
                    code="ABNORMAL_TALK_TIME_ESTIMATE",
                    title="Anomalous Average Talk Time Estimate",
                    description=(
                        f"Estimated average agent talk duration is {pacing.ewma_talk_time:.1f}s, "
                        f"outside typical operational bounds (15s to 400s)."
                    ),
                    severity=AlertSeverity.WARNING,
                    evidence={"ewma_talk_time": pacing.ewma_talk_time},
                )
            )

        # 4. Check Low-Confidence Telemetry Sample Count
        if pacing.sample_count < 10:
            findings.append(
                Finding(
                    code="LOW_CONFIDENCE_PACING_TELEMETRY",
                    title="Pacing Operating with Low Sample Size",
                    description=(
                        f"Pacing engine has only {pacing.sample_count} historical call observation(s). "
                        f"Statistical dampening factor is actively constraining proposal sizes."
                    ),
                    severity=AlertSeverity.INFO,
                    evidence={"sample_count": pacing.sample_count},
                    is_actionable=False,
                )
            )

        # 5. Explain Discrepancy Between Proposed Calls and Approved Calls
        if safety.latest_requested_calls > safety.latest_approved_calls:
            reduction = safety.latest_requested_calls - safety.latest_approved_calls
            findings.append(
                Finding(
                    code="SAFETY_CLAMPED_PACING_PROPOSAL",
                    title="Safety Controller Clamped Pacing Proposal",
                    description=(
                        f"Pacing proposed {safety.latest_requested_calls} call(s), but Safety Controller "
                        f"clamped authorization to {safety.latest_approved_calls} call(s) (reduced by {reduction}). "
                        f"Decision: {safety.latest_decision} ({safety.latest_reason})."
                    ),
                    severity=AlertSeverity.INFO if safety.latest_decision == "REDUCE" else AlertSeverity.WARNING,
                    evidence={
                        "requested_calls": safety.latest_requested_calls,
                        "approved_calls": safety.latest_approved_calls,
                        "safety_decision": safety.latest_decision,
                        "reason": safety.latest_reason,
                    },
                )
            )

        evidence: Dict[str, Any] = {
            "pacing_telemetry": {
                "latest_proposed_calls": pacing.latest_proposed_calls,
                "ewma_answer_rate": pacing.ewma_answer_rate,
                "ewma_talk_time": pacing.ewma_talk_time,
                "sample_count": pacing.sample_count,
                "consecutive_zero_proposals": pacing.consecutive_zero_proposals,
            },
            "safety_telemetry": {
                "latest_decision": safety.latest_decision,
                "latest_requested_calls": safety.latest_requested_calls,
                "latest_approved_calls": safety.latest_approved_calls,
                "reason": safety.latest_reason,
                "circuit_state": safety.circuit_state,
            },
        }

        confidence = 1.0 if pacing.sample_count >= 10 else 0.70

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
