"""Deterministic anomaly detection engine evaluating operational telemetry."""
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, TYPE_CHECKING

from smartdialer.application.supervision.alerts.models import (
    AnomalyAlert,
    AnomalyType,
    AlertSeverity,
)
from smartdialer.application.supervision.telemetry import TelemetrySnapshot

if TYPE_CHECKING:
    from smartdialer.application.supervision.models import SupervisoryResult


@dataclass(frozen=True)
class AnomalyThresholds:
    """Configurable thresholds for operational anomaly detection."""
    answer_rate_high_threshold: float = 0.60
    answer_rate_low_threshold: float = 0.05
    min_sample_count_for_answer_rate: int = 10
    provider_latency_warning_ms: float = 300.0
    provider_latency_critical_ms: float = 800.0
    provider_failure_rate_threshold: float = 0.10
    webhook_backlog_count_threshold: int = 20
    webhook_backlog_age_seconds_threshold: float = 10.0
    reconciliation_backlog_count_threshold: int = 5
    reconciliation_oldest_age_seconds_threshold: float = 120.0
    submission_unknown_threshold: int = 3
    stale_heartbeat_threshold: int = 2
    min_failed_calls_for_collapse: int = 10
    failure_rate_collapse_threshold: float = 0.50


class AnomalyDetector:
    """
    Deterministic detector scanning TelemetrySnapshot and SupervisoryResult findings
    across the ten mandatory anomaly categories.
    """
    def __init__(self, thresholds: Optional[AnomalyThresholds] = None):
        self.thresholds = thresholds or AnomalyThresholds()

    def detect_anomalies(
        self,
        telemetry: TelemetrySnapshot,
        agent_results: Optional[List["SupervisoryResult"]] = None,
        correlation_id: Optional[str] = None,
    ) -> List[AnomalyAlert]:
        alerts: List[AnomalyAlert] = []
        corr_id = correlation_id or telemetry.correlation_id
        campaign_id = telemetry.campaign.campaign_id if telemetry.campaign else None

        # 1. Sudden Answer-Rate Changes
        pacing = telemetry.pacing
        if pacing.sample_count >= self.thresholds.min_sample_count_for_answer_rate:
            if pacing.ewma_answer_rate > self.thresholds.answer_rate_high_threshold:
                alerts.append(
                    AnomalyAlert.create(
                        source_agent="PacingAnalystAgent",
                        anomaly_type=AnomalyType.SUDDEN_ANSWER_RATE_CHANGE,
                        severity=AlertSeverity.WARNING,
                        summary=f"Smoothed answer rate abnormally high: {pacing.ewma_answer_rate * 100:.1f}%",
                        evidence={
                            "ewma_answer_rate": pacing.ewma_answer_rate,
                            "threshold": self.thresholds.answer_rate_high_threshold,
                            "sample_count": pacing.sample_count,
                        },
                        campaign_id=campaign_id,
                        correlation_id=corr_id,
                    )
                )
            elif pacing.ewma_answer_rate < self.thresholds.answer_rate_low_threshold:
                alerts.append(
                    AnomalyAlert.create(
                        source_agent="PacingAnalystAgent",
                        anomaly_type=AnomalyType.SUDDEN_ANSWER_RATE_CHANGE,
                        severity=AlertSeverity.WARNING,
                        summary=f"Smoothed answer rate collapsed below safe threshold: {pacing.ewma_answer_rate * 100:.1f}%",
                        evidence={
                            "ewma_answer_rate": pacing.ewma_answer_rate,
                            "threshold": self.thresholds.answer_rate_low_threshold,
                            "sample_count": pacing.sample_count,
                        },
                        campaign_id=campaign_id,
                        correlation_id=corr_id,
                    )
                )

        # 2. Provider Latency Spikes
        for prov_name, stats in telemetry.providers.items():
            if stats.latency_ms >= self.thresholds.provider_latency_critical_ms:
                alerts.append(
                    AnomalyAlert.create(
                        source_agent="ProviderHealthAgent",
                        anomaly_type=AnomalyType.PROVIDER_LATENCY_SPIKE,
                        severity=AlertSeverity.CRITICAL,
                        summary=f"Provider '{prov_name}' latency critical: {stats.latency_ms:.1f}ms",
                        evidence={
                            "provider": prov_name,
                            "latency_ms": stats.latency_ms,
                            "critical_threshold": self.thresholds.provider_latency_critical_ms,
                        },
                        campaign_id=campaign_id,
                        correlation_id=corr_id,
                    )
                )
            elif stats.latency_ms >= self.thresholds.provider_latency_warning_ms:
                alerts.append(
                    AnomalyAlert.create(
                        source_agent="ProviderHealthAgent",
                        anomaly_type=AnomalyType.PROVIDER_LATENCY_SPIKE,
                        severity=AlertSeverity.HIGH,
                        summary=f"Provider '{prov_name}' latency elevated: {stats.latency_ms:.1f}ms",
                        evidence={
                            "provider": prov_name,
                            "latency_ms": stats.latency_ms,
                            "warning_threshold": self.thresholds.provider_latency_warning_ms,
                        },
                        campaign_id=campaign_id,
                        correlation_id=corr_id,
                    )
                )

        # 3. Provider Failure-Rate Spikes
        for prov_name, stats in telemetry.providers.items():
            if stats.error_rate >= self.thresholds.provider_failure_rate_threshold:
                alerts.append(
                    AnomalyAlert.create(
                        source_agent="ProviderHealthAgent",
                        anomaly_type=AnomalyType.PROVIDER_FAILURE_RATE_SPIKE,
                        severity=AlertSeverity.HIGH,
                        summary=f"Provider '{prov_name}' failure rate spike: {stats.error_rate * 100:.1f}%",
                        evidence={
                            "provider": prov_name,
                            "error_rate": stats.error_rate,
                            "threshold": self.thresholds.provider_failure_rate_threshold,
                        },
                        campaign_id=campaign_id,
                        correlation_id=corr_id,
                    )
                )

        # 4. Circuit-Breaker OPEN Transitions
        for prov_name, stats in telemetry.providers.items():
            if stats.circuit_state == "OPEN":
                alerts.append(
                    AnomalyAlert.create(
                        source_agent="ProviderHealthAgent",
                        anomaly_type=AnomalyType.CIRCUIT_BREAKER_OPEN,
                        severity=AlertSeverity.CRITICAL,
                        summary=f"Telecom provider '{prov_name}' circuit breaker is OPEN",
                        evidence={
                            "provider": prov_name,
                            "consecutive_failures": stats.consecutive_failures,
                            "open_transitions": stats.open_transitions_count,
                        },
                        campaign_id=campaign_id,
                        correlation_id=corr_id,
                    )
                )

        # 5. Growing Webhook Processing Backlog
        events = telemetry.events
        if (
            events.pending_count >= self.thresholds.webhook_backlog_count_threshold
            or events.oldest_pending_age_seconds >= self.thresholds.webhook_backlog_age_seconds_threshold
        ):
            alerts.append(
                AnomalyAlert.create(
                    source_agent="ProviderHealthAgent",
                    anomaly_type=AnomalyType.WEBHOOK_PROCESSING_BACKLOG,
                    severity=AlertSeverity.HIGH,
                    summary=(
                        f"Webhook processing backlog: {events.pending_count} pending events, "
                        f"oldest age {events.oldest_pending_age_seconds:.1f}s"
                    ),
                    evidence={
                        "pending_count": events.pending_count,
                        "processing_count": events.processing_count,
                        "oldest_pending_age_seconds": events.oldest_pending_age_seconds,
                    },
                    campaign_id=campaign_id,
                    correlation_id=corr_id,
                )
            )

        # 6. Growing Reconciliation Backlog
        recon = telemetry.reconciliation
        if (
            recon.unresolved_count >= self.thresholds.reconciliation_backlog_count_threshold
            or recon.oldest_unresolved_seconds >= self.thresholds.reconciliation_oldest_age_seconds_threshold
        ):
            alerts.append(
                AnomalyAlert.create(
                    source_agent="ReconciliationAgent",
                    anomaly_type=AnomalyType.RECONCILIATION_BACKLOG,
                    severity=AlertSeverity.HIGH,
                    summary=(
                        f"Reconciliation backlog: {recon.unresolved_count} unresolved call(s), "
                        f"oldest age {recon.oldest_unresolved_seconds:.1f}s"
                    ),
                    evidence={
                        "unresolved_count": recon.unresolved_count,
                        "oldest_unresolved_seconds": recon.oldest_unresolved_seconds,
                        "quarantined_agents": recon.quarantined_agents_count,
                    },
                    campaign_id=campaign_id,
                    correlation_id=corr_id,
                )
            )

        # 7. Excessive SUBMISSION_UNKNOWN Calls
        if telemetry.calls.submission_unknown_count >= self.thresholds.submission_unknown_threshold:
            alerts.append(
                AnomalyAlert.create(
                    source_agent="ProviderHealthAgent",
                    anomaly_type=AnomalyType.EXCESSIVE_SUBMISSION_UNKNOWN,
                    severity=AlertSeverity.CRITICAL,
                    summary=f"Excessive SUBMISSION_UNKNOWN calls: {telemetry.calls.submission_unknown_count} in flight",
                    evidence={
                        "submission_unknown_count": telemetry.calls.submission_unknown_count,
                        "threshold": self.thresholds.submission_unknown_threshold,
                    },
                    campaign_id=campaign_id,
                    correlation_id=corr_id,
                )
            )

        # 8. Excessive Stale Agent Heartbeats
        if telemetry.agents.stale_heartbeat_count >= self.thresholds.stale_heartbeat_threshold:
            alerts.append(
                AnomalyAlert.create(
                    source_agent="SafetyAuditAgent",
                    anomaly_type=AnomalyType.EXCESSIVE_STALE_HEARTBEATS,
                    severity=AlertSeverity.HIGH,
                    summary=f"Excessive stale heartbeats: {telemetry.agents.stale_heartbeat_count} available agents lapsed",
                    evidence={
                        "stale_heartbeat_count": telemetry.agents.stale_heartbeat_count,
                        "available_agents": telemetry.agents.available_count,
                    },
                    campaign_id=campaign_id,
                    correlation_id=corr_id,
                )
            )

        # 9. Campaign Throughput Collapse
        calls = telemetry.calls
        terminal_total = calls.completed_count + calls.failed_count
        if (
            terminal_total >= self.thresholds.min_failed_calls_for_collapse
            and (calls.failed_count / terminal_total) >= self.thresholds.failure_rate_collapse_threshold
        ):
            alerts.append(
                AnomalyAlert.create(
                    source_agent="CampaignSupervisorAgent",
                    anomaly_type=AnomalyType.CAMPAIGN_THROUGHPUT_COLLAPSE,
                    severity=AlertSeverity.HIGH,
                    summary=(
                        f"Campaign throughput collapse: failure rate {(calls.failed_count / terminal_total) * 100:.1f}% "
                        f"({calls.failed_count} failed of {terminal_total} terminal)"
                    ),
                    evidence={
                        "failed_count": calls.failed_count,
                        "completed_count": calls.completed_count,
                        "terminal_total": terminal_total,
                    },
                    campaign_id=campaign_id,
                    correlation_id=corr_id,
                )
            )

        # 10. Potential Safety Invariant Violations (from SafetyAuditAgent findings or direct checks)
        camp = telemetry.campaign
        if camp and camp.max_concurrent_calls > 0:
            if calls.active_calls_count > camp.max_concurrent_calls:
                alerts.append(
                    AnomalyAlert.create(
                        source_agent="SafetyAuditAgent",
                        anomaly_type=AnomalyType.SAFETY_INVARIANT_VIOLATION,
                        severity=AlertSeverity.CRITICAL,
                        summary=(
                            f"Safety Invariant Violation: Active calls ({calls.active_calls_count}) "
                            f"exceeds ceiling ({camp.max_concurrent_calls})"
                        ),
                        evidence={
                            "active_calls": calls.active_calls_count,
                            "max_concurrent_calls": camp.max_concurrent_calls,
                            "invariant": "OVERDIAL_CEILING_EXCEEDED",
                        },
                        campaign_id=campaign_id,
                        correlation_id=corr_id,
                    )
                )

        # Also inspect agent findings for any CRITICAL invariant findings
        if agent_results:
            for res in agent_results:
                for f in res.findings:
                    if f.severity == AlertSeverity.CRITICAL and f.code in (
                        "ORPHAN_CONNECTED_CALL_INVARIANT_VIOLATION",
                        "PREMATURE_AGENT_RELEASE_ANOMALY",
                        "SAFETY_REJECTION_BYPASS_DETECTED",
                    ):
                        alerts.append(
                            AnomalyAlert.create(
                                source_agent=res.agent_name,
                                anomaly_type=AnomalyType.SAFETY_INVARIANT_VIOLATION,
                                severity=AlertSeverity.CRITICAL,
                                summary=f"Safety Invariant Violation: {f.title}",
                                evidence=f.evidence,
                                campaign_id=campaign_id,
                                correlation_id=corr_id,
                            )
                        )

        return alerts
