"""Bounded supervisory execution and orchestration layer."""
import asyncio
import logging
import uuid
from datetime import datetime, timezone
from typing import Dict, List, Optional

from smartdialer.application.supervision.agents import (
    CampaignSupervisorAgent,
    PacingAnalystAgent,
    ProviderHealthAgent,
    ReconciliationAgent,
    SafetyAuditAgent,
)
from smartdialer.application.supervision.alerts.alert_sink import IAlertSink
from smartdialer.application.supervision.alerts.anomaly_detector import AnomalyDetector
from smartdialer.application.supervision.alerts.models import AlertSeverity, AnomalyAlert
from smartdialer.application.supervision.base import ISupervisoryAgent
from smartdialer.application.supervision.models import (
    ConsolidatedSupervisoryReport,
    Finding,
    SupervisoryResult,
    SupervisoryStatus,
)
from smartdialer.application.supervision.telemetry import ReadOnlyTelemetryService, TelemetrySnapshot

logger = logging.getLogger(__name__)


class SupervisoryOrchestrator:
    """
    Coordinates read-only telemetry sampling, parallel execution of the five supervisory agents,
    anomaly detection, alert sink emission, and consolidated report generation.
    
    CRITICAL ARCHITECTURAL CONSTRAINTS:
    - Purely observational: cannot execute recommendations.
    - Failure isolated: one agent crash or timeout does not suppress other agents.
    - Concurrency bounded: non-overlapping run locks per campaign.
    - Bounded execution timeouts.
    """

    def __init__(
        self,
        telemetry_service: ReadOnlyTelemetryService,
        alert_sink: IAlertSink,
        anomaly_detector: Optional[AnomalyDetector] = None,
        agent_timeout_seconds: float = 2.0,
    ):
        self._telemetry_service = telemetry_service
        self._alert_sink = alert_sink
        self._anomaly_detector = anomaly_detector or AnomalyDetector()
        self._agent_timeout_seconds = agent_timeout_seconds

        # Instantiate the five bounded supervisory agents
        self._agents: List[ISupervisoryAgent] = [
            CampaignSupervisorAgent(),
            PacingAnalystAgent(),
            ProviderHealthAgent(),
            ReconciliationAgent(),
            SafetyAuditAgent(),
        ]

        # Concurrency guards preventing overlapping evaluations for the same campaign
        self._campaign_locks: Dict[Optional[int], asyncio.Lock] = {}

    def _get_lock(self, campaign_id: Optional[int]) -> asyncio.Lock:
        if campaign_id not in self._campaign_locks:
            self._campaign_locks[campaign_id] = asyncio.Lock()
        return self._campaign_locks[campaign_id]

    async def run_assessment(
        self,
        campaign_id: Optional[int] = None,
        correlation_id: Optional[str] = None,
    ) -> ConsolidatedSupervisoryReport:
        """
        Execute a complete bounded supervisory assessment.
        """
        corr_id = correlation_id or f"corr_{uuid.uuid4().hex[:12]}"
        now = datetime.now(timezone.utc)
        report_id = f"sup_rep_{uuid.uuid4().hex[:12]}"
        degraded_reasons: List[str] = []

        lock = self._get_lock(campaign_id)
        # Prevent overlapping runs from corrupting assessment state
        async with lock:
            # 1. Obtain Bounded Telemetry Snapshot
            telemetry: TelemetrySnapshot
            try:
                telemetry = await self._telemetry_service.get_telemetry_snapshot(
                    campaign_id=campaign_id,
                    correlation_id=corr_id,
                )
            except Exception as e:
                logger.error(f"Failed to query telemetry for campaign {campaign_id}: {e}", exc_info=True)
                telemetry = TelemetrySnapshot.empty(correlation_id=corr_id)
                degraded_reasons.append(f"Telemetry query failed: {str(e)}")

            if not telemetry.is_complete:
                degraded_reasons.extend(
                    [f"Missing telemetry field: {f}" for f in telemetry.missing_fields]
                )

            # 2. Invoke Supervisory Agents in Parallel with Timeout and Failure Isolation
            agent_results: Dict[str, SupervisoryResult] = {}

            async def _run_agent(agent: ISupervisoryAgent) -> SupervisoryResult:
                try:
                    return await asyncio.wait_for(
                        agent.evaluate(telemetry, correlation_id=corr_id),
                        timeout=self._agent_timeout_seconds,
                    )
                except asyncio.TimeoutError:
                    logger.warning(f"Supervisory agent {agent.agent_name} timed out after {self._agent_timeout_seconds}s")
                    return SupervisoryResult(
                        agent_name=agent.agent_name,
                        campaign_id=campaign_id,
                        evaluated_at=datetime.now(timezone.utc),
                        status=SupervisoryStatus.DEGRADED,
                        findings=[
                            Finding(
                                code="AGENT_TIMEOUT",
                                title=f"Agent {agent.agent_name} Evaluation Timed Out",
                                description=f"Agent exceeded maximum execution budget ({self._agent_timeout_seconds}s).",
                                severity=AlertSeverity.WARNING,
                                evidence={"timeout_seconds": self._agent_timeout_seconds},
                            )
                        ],
                        evidence={"error": "TIMEOUT"},
                        recommendations=[],
                        confidence=0.0,
                        correlation_id=corr_id,
                        is_telemetry_complete=False,
                    )
                except Exception as ex:
                    logger.error(f"Supervisory agent {agent.agent_name} raised unhandled exception: {ex}", exc_info=True)
                    return SupervisoryResult(
                        agent_name=agent.agent_name,
                        campaign_id=campaign_id,
                        evaluated_at=datetime.now(timezone.utc),
                        status=SupervisoryStatus.DEGRADED,
                        findings=[
                            Finding(
                                code="AGENT_EXECUTION_FAILURE",
                                title=f"Agent {agent.agent_name} Failed During Evaluation",
                                description=f"Agent raised internal error: {str(ex)}",
                                severity=AlertSeverity.HIGH,
                                evidence={"exception": str(ex)},
                            )
                        ],
                        evidence={"error": str(ex)},
                        recommendations=[],
                        confidence=0.0,
                        correlation_id=corr_id,
                        is_telemetry_complete=False,
                    )

            # Gather all agents concurrently
            raw_evaluations = await asyncio.gather(
                *[_run_agent(agent) for agent in self._agents]
            )

            for res in raw_evaluations:
                agent_results[res.agent_name] = res
                if res.status in (SupervisoryStatus.DEGRADED, SupervisoryStatus.INCOMPLETE):
                    degraded_reasons.append(f"Agent {res.agent_name} status: {res.status.value}")
                    if "error" in res.evidence:
                        degraded_reasons.append(f"Agent {res.agent_name} error: {res.evidence['error']}")

            # 3. Run Anomaly Detection across Telemetry & Agent Findings
            detected_alerts: List[AnomalyAlert] = []
            try:
                detected_alerts = self._anomaly_detector.detect_anomalies(
                    telemetry=telemetry,
                    agent_results=list(agent_results.values()),
                    correlation_id=corr_id,
                )
            except Exception as e:
                logger.error(f"Anomaly detector failed: {e}", exc_info=True)
                degraded_reasons.append(f"Anomaly detector error: {str(e)}")

            # 4. Dispatch Alerts to Sink Idempotently
            for alert in detected_alerts:
                try:
                    await self._alert_sink.emit_alert(alert)
                except Exception as e:
                    logger.error(f"Failed to emit alert {alert.alert_id} to sink: {e}")
                    degraded_reasons.append(f"Alert sink delivery failure for {alert.alert_id}")

            # 5. Fetch Currently Active Alerts for this Campaign
            active_alerts: List[AnomalyAlert] = []
            try:
                active_alerts = await self._alert_sink.get_active_alerts(campaign_id=campaign_id)
            except Exception as e:
                logger.error(f"Failed to fetch active alerts from sink: {e}")

            # 6. Compute Consolidated Status
            overall_status = SupervisoryStatus.HEALTHY
            if any(a.severity == AlertSeverity.CRITICAL for a in active_alerts) or any(
                r.status == SupervisoryStatus.CRITICAL for r in agent_results.values()
            ):
                overall_status = SupervisoryStatus.CRITICAL
            elif any(a.severity == AlertSeverity.HIGH for a in active_alerts) or any(
                r.status == SupervisoryStatus.DEGRADED for r in agent_results.values()
            ):
                overall_status = SupervisoryStatus.DEGRADED
            elif any(a.severity == AlertSeverity.WARNING for a in active_alerts) or any(
                r.status == SupervisoryStatus.WARNING for r in agent_results.values()
            ):
                overall_status = SupervisoryStatus.WARNING
            elif not telemetry.is_complete:
                overall_status = SupervisoryStatus.INCOMPLETE

            is_complete = telemetry.is_complete and all(
                r.is_telemetry_complete for r in agent_results.values()
            )

            return ConsolidatedSupervisoryReport(
                report_id=report_id,
                campaign_id=campaign_id,
                timestamp=now,
                overall_status=overall_status,
                agent_results=agent_results,
                active_alerts=active_alerts,
                correlation_id=corr_id,
                is_complete=is_complete,
                degraded_reasons=degraded_reasons,
            )
