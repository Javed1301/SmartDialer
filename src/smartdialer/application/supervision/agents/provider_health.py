"""ProviderHealthAgent monitoring telecom carrier reliability and webhook ingestion backlogs."""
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


class ProviderHealthAgent(ISupervisoryAgent):
    """
    Supervises telecom provider reliability, carrier latency, submission errors,
    and webhook processing backlogs.
    Advisory only: never triggers provider dispatches or operates the circuit breaker.
    """

    @property
    def agent_name(self) -> str:
        return "ProviderHealthAgent"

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

        # 1. Inspect Individual Providers
        for prov_name, stats in telemetry.providers.items():
            # Check Circuit Breaker State
            if stats.circuit_state == "OPEN":
                findings.append(
                    Finding(
                        code="CIRCUIT_BREAKER_OPEN",
                        title=f"Provider '{prov_name}' Circuit Breaker is OPEN",
                        description=(
                            f"Telecom carrier '{prov_name}' circuit breaker has tripped to OPEN after "
                            f"{stats.consecutive_failures} consecutive failures. Outbound dispatch is halted."
                        ),
                        severity=AlertSeverity.CRITICAL,
                        evidence={
                            "provider": prov_name,
                            "circuit_state": stats.circuit_state,
                            "consecutive_failures": stats.consecutive_failures,
                            "open_transitions": stats.open_transitions_count,
                        },
                    )
                )
                recommendations.append(
                    Recommendation(
                        recommendation_id=f"rec_{uuid.uuid4().hex[:8]}",
                        finding_code="CIRCUIT_BREAKER_OPEN",
                        title=f"Investigate Carrier '{prov_name}' Outage and Enable Secondary Route",
                        rationale="Carrier circuit is completely open, preventing new call submissions.",
                        suggested_next_step="Inspect carrier incident dashboard, check upstream SIP trunks, or fail over to backup provider.",
                        severity=AlertSeverity.CRITICAL,
                    )
                )
                overall_status = SupervisoryStatus.CRITICAL

            elif stats.circuit_state == "HALF_OPEN":
                findings.append(
                    Finding(
                        code="CIRCUIT_BREAKER_HALF_OPEN",
                        title=f"Provider '{prov_name}' Circuit Breaker in HALF_OPEN Recovery",
                        description=f"Carrier '{prov_name}' is probing recovery with single-flight test dispatches.",
                        severity=AlertSeverity.WARNING,
                        evidence={"provider": prov_name, "circuit_state": stats.circuit_state},
                    )
                )
                if overall_status != SupervisoryStatus.CRITICAL:
                    overall_status = SupervisoryStatus.DEGRADED

            # Check Latency Spikes (> 400ms)
            if stats.latency_ms > 400.0:
                severity = AlertSeverity.CRITICAL if stats.latency_ms > 1000.0 else AlertSeverity.HIGH
                findings.append(
                    Finding(
                        code="PROVIDER_LATENCY_SPIKE",
                        title=f"Provider '{prov_name}' Experiencing Severe Latency Spike",
                        description=(
                            f"Carrier round-trip latency has spiked to {stats.latency_ms:.1f}ms "
                            f"(normal threshold <= 200ms). This slows call turnover and dampens pacing."
                        ),
                        severity=severity,
                        evidence={"provider": prov_name, "latency_ms": stats.latency_ms},
                    )
                )
                recommendations.append(
                    Recommendation(
                        recommendation_id=f"rec_{uuid.uuid4().hex[:8]}",
                        finding_code="PROVIDER_LATENCY_SPIKE",
                        title=f"Investigate Network Latency with Carrier '{prov_name}'",
                        rationale="High dispatch latency risks HTTP request timeouts and outbox thread saturation.",
                        suggested_next_step="Trace HTTP round-trip latency and check DNS/TLS handshake overhead.",
                        severity=severity,
                    )
                )
                if overall_status == SupervisoryStatus.HEALTHY:
                    overall_status = SupervisoryStatus.DEGRADED

            # Check Error Rate Spikes (> 10%)
            if stats.error_rate > 0.10:
                findings.append(
                    Finding(
                        code="PROVIDER_FAILURE_RATE_SPIKE",
                        title=f"Provider '{prov_name}' Elevated Error Rate",
                        description=(
                            f"Carrier submission failure rate is {stats.error_rate * 100:.1f}%, "
                            f"exceeding safe operational threshold (10.0%)."
                        ),
                        severity=AlertSeverity.HIGH,
                        evidence={"provider": prov_name, "error_rate": stats.error_rate},
                    )
                )
                recommendations.append(
                    Recommendation(
                        recommendation_id=f"rec_{uuid.uuid4().hex[:8]}",
                        finding_code="PROVIDER_FAILURE_RATE_SPIKE",
                        title=f"Inspect Carrier '{prov_name}' HTTP Error Responses",
                        rationale="Persistent carrier errors will trip the circuit breaker and abort dialing campaigns.",
                        suggested_next_step="Inspect carrier error payloads for HTTP 429 Rate Limited or 503 Overloaded.",
                        severity=AlertSeverity.HIGH,
                    )
                )
                if overall_status == SupervisoryStatus.HEALTHY:
                    overall_status = SupervisoryStatus.DEGRADED

        # 2. Inspect Submission Unknown Calls
        if telemetry.calls.submission_unknown_count > 0:
            severity = AlertSeverity.CRITICAL if telemetry.calls.submission_unknown_count >= 5 else AlertSeverity.HIGH
            findings.append(
                Finding(
                    code="EXCESSIVE_SUBMISSION_UNKNOWN",
                    title="Calls in SUBMISSION_UNKNOWN Status Detected",
                    description=(
                        f"There are {telemetry.calls.submission_unknown_count} call(s) in SUBMISSION_UNKNOWN status. "
                        f"Telecom dispatch outcome is indeterminate due to request timeouts or network disconnection."
                    ),
                    severity=severity,
                    evidence={"submission_unknown_count": telemetry.calls.submission_unknown_count},
                )
            )
            recommendations.append(
                Recommendation(
                    recommendation_id=f"rec_{uuid.uuid4().hex[:8]}",
                    finding_code="EXCESSIVE_SUBMISSION_UNKNOWN",
                    title="Execute Carrier Inquiry and Reconciliation for Indeterminate Submissions",
                    rationale="Indeterminate calls hold agent or borrower resources in lease lock until reconciled.",
                    suggested_next_step="Run provider call inquiry using the idempotency key before timing out.",
                    severity=severity,
                )
            )
            if overall_status != SupervisoryStatus.CRITICAL:
                overall_status = SupervisoryStatus.DEGRADED

        # 3. Inspect Webhook Event Ingestion Backlog
        events = telemetry.events
        if events.pending_count > 20 or events.oldest_pending_age_seconds > 10.0:
            findings.append(
                Finding(
                    code="WEBHOOK_PROCESSING_BACKLOG",
                    title="Growing Webhook Processing Backlog",
                    description=(
                        f"Webhook ingestion queue has {events.pending_count} pending and {events.processing_count} "
                        f"processing event(s). Oldest pending event age: {events.oldest_pending_age_seconds:.1f}s."
                    ),
                    severity=AlertSeverity.HIGH,
                    evidence={
                        "pending_count": events.pending_count,
                        "processing_count": events.processing_count,
                        "oldest_pending_age_seconds": events.oldest_pending_age_seconds,
                    },
                )
            )
            recommendations.append(
                Recommendation(
                    recommendation_id=f"rec_{uuid.uuid4().hex[:8]}",
                    finding_code="WEBHOOK_PROCESSING_BACKLOG",
                    title="Scale Webhook Ingestion Workers or Check Database Commit Locks",
                    rationale="Delayed event processing leads to stale call states and miscalculated agent availability.",
                    suggested_next_step="Inspect ProviderEventProcessor worker queue and check for database contention.",
                    severity=AlertSeverity.HIGH,
                )
            )
            if overall_status == SupervisoryStatus.HEALTHY:
                overall_status = SupervisoryStatus.DEGRADED

        evidence: Dict[str, Any] = {
            "provider_stats": {
                name: {
                    "circuit": s.circuit_state,
                    "latency_ms": s.latency_ms,
                    "error_rate": s.error_rate,
                    "consecutive_failures": s.consecutive_failures,
                }
                for name, s in telemetry.providers.items()
            },
            "events_backlog": {
                "pending": events.pending_count,
                "processing": events.processing_count,
                "oldest_pending_age_s": events.oldest_pending_age_seconds,
            },
            "submission_unknown_calls": telemetry.calls.submission_unknown_count,
        }

        return SupervisoryResult(
            agent_name=self.agent_name,
            campaign_id=campaign_id,
            evaluated_at=now,
            status=overall_status,
            findings=findings,
            evidence=evidence,
            recommendations=recommendations,
            confidence=1.0 if telemetry.is_complete else 0.70,
            correlation_id=correlation_id,
            is_telemetry_complete=telemetry.is_complete,
        )
