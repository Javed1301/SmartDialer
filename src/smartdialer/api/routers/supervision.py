"""FastAPI router exposing read-only supervisory endpoints."""
from datetime import datetime, timezone
import logging
from typing import List, Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status

from smartdialer.api.dependencies import (
    get_supervisory_orchestrator,
    get_alert_sink,
    get_read_only_telemetry,
)
from smartdialer.api.schemas.supervision import (
    ConsolidatedReportResponse,
    SystemSupervisionStatusResponse,
    AnomalyAlertSchema,
    ProviderHealthResponse,
    ReconciliationSupervisionResponse,
    SafetyAuditResponse,
    RecommendationSchema,
    FindingSchema,
)
from smartdialer.core.security import AuthenticatedUser, UserRole, require_roles
from smartdialer.application.supervision.orchestrator import SupervisoryOrchestrator
from smartdialer.application.supervision.alerts.alert_sink import IAlertSink
from smartdialer.application.supervision.telemetry import ReadOnlyTelemetryService
from smartdialer.application.supervision.explainability import (
    ProviderExplainer,
    ReconciliationExplainer,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/supervision", tags=["Supervision"])

_READ_ROLES = require_roles(UserRole.ADMIN, UserRole.SUPERVISOR, UserRole.VIEWER)


@router.get(
    "/status",
    response_model=SystemSupervisionStatusResponse,
    summary="Get system-wide supervisory health status",
)
async def get_system_supervision_status(
    orchestrator: SupervisoryOrchestrator = Depends(get_supervisory_orchestrator),
    alert_sink: IAlertSink = Depends(get_alert_sink),
    telemetry_service: ReadOnlyTelemetryService = Depends(get_read_only_telemetry),
    _user: AuthenticatedUser = Depends(_READ_ROLES),
):
    """
    Returns high-level system supervisory health without triggering operational commands.
    """
    corr_id = f"corr_stat_{uuid.uuid4().hex[:8]}"
    telemetry = await telemetry_service.get_telemetry_snapshot(correlation_id=corr_id)
    active_alerts = await alert_sink.get_active_alerts()

    has_critical = any(a.severity.value == "CRITICAL" for a in active_alerts)
    has_high = any(a.severity.value == "HIGH" for a in active_alerts)
    has_warning = any(a.severity.value == "WARNING" for a in active_alerts)

    if has_critical:
        overall_status = "CRITICAL"
    elif has_high:
        overall_status = "DEGRADED"
    elif has_warning:
        overall_status = "WARNING"
    elif not telemetry.is_complete:
        overall_status = "INCOMPLETE"
    else:
        overall_status = "HEALTHY"

    return SystemSupervisionStatusResponse(
        overall_status=overall_status,
        active_alerts_count=len(active_alerts),
        unresolved_calls_count=telemetry.reconciliation.unresolved_count,
        quarantined_agents_count=telemetry.agents.quarantined_count,
        evaluated_at=datetime.now(timezone.utc),
        correlation_id=corr_id,
    )


@router.get(
    "/campaigns/{campaign_id}",
    response_model=ConsolidatedReportResponse,
    summary="Evaluate and retrieve consolidated supervisory report for a campaign",
)
async def get_campaign_supervisory_report(
    campaign_id: int,
    orchestrator: SupervisoryOrchestrator = Depends(get_supervisory_orchestrator),
    _user: AuthenticatedUser = Depends(_READ_ROLES),
):
    """
    Runs a bounded, read-only supervisory assessment for the specified campaign.
    Evaluates all five bounded supervisory agents concurrently with zero dispatch capability.
    """
    corr_id = f"corr_camp_{campaign_id}_{uuid.uuid4().hex[:8]}"
    report = await orchestrator.run_assessment(campaign_id=campaign_id, correlation_id=corr_id)
    return report


@router.get(
    "/campaigns/{campaign_id}/alerts",
    response_model=List[AnomalyAlertSchema],
    summary="List active anomaly alerts for a campaign",
)
async def get_campaign_alerts(
    campaign_id: int,
    alert_sink: IAlertSink = Depends(get_alert_sink),
    _user: AuthenticatedUser = Depends(_READ_ROLES),
):
    """
    Retrieve currently active anomaly alerts for the campaign.
    """
    alerts = await alert_sink.get_active_alerts(campaign_id=campaign_id)
    return alerts


@router.get(
    "/reconciliation",
    response_model=ReconciliationSupervisionResponse,
    summary="Supervise unresolved calls and reconciliation workloads",
)
async def get_reconciliation_supervision(
    campaign_id: Optional[int] = Query(None, description="Optional campaign filter"),
    telemetry_service: ReadOnlyTelemetryService = Depends(get_read_only_telemetry),
    _user: AuthenticatedUser = Depends(_READ_ROLES),
):
    """
    Observational inspection of unresolved, escalated, and quarantined calls.
    Returns prioritized case investigations. Strictly read-only; cannot clear quarantines.
    """
    corr_id = f"corr_recon_{uuid.uuid4().hex[:8]}"
    telemetry = await telemetry_service.get_telemetry_snapshot(campaign_id=campaign_id, correlation_id=corr_id)
    recon = telemetry.reconciliation

    explained_cases = [
        ReconciliationExplainer.explain_unresolved_case(c)
        for c in recon.unresolved_cases
    ]

    recs: List[RecommendationSchema] = []
    for c in recon.unresolved_cases[:5]:
        explanation = ReconciliationExplainer.explain_unresolved_case(c)
        recs.append(
            RecommendationSchema(
                recommendation_id=f"rec_api_{c.call_id}",
                finding_code="UNRESOLVED_CALL_INVESTIGATION",
                title=f"Investigate Call {c.call_id} ({c.call_status})",
                rationale=c.failure_reason or "Ambiguous carrier termination or timeout",
                suggested_next_step=explanation["recommended_investigation_step"],
                severity="CRITICAL" if c.is_escalated else "HIGH",
                is_executable=False,
            )
        )

    return ReconciliationSupervisionResponse(
        unresolved_count=recon.unresolved_count,
        quarantined_agents_count=recon.quarantined_agents_count,
        under_reconciliation_borrowers_count=recon.under_reconciliation_borrowers_count,
        oldest_unresolved_seconds=recon.oldest_unresolved_seconds,
        cases=explained_cases,
        recommendations=recs,
        timestamp=datetime.now(timezone.utc),
    )


@router.get(
    "/providers",
    response_model=ProviderHealthResponse,
    summary="Supervise telecom provider latency, circuit breakers, and error rates",
)
async def get_provider_supervision(
    telemetry_service: ReadOnlyTelemetryService = Depends(get_read_only_telemetry),
    _user: AuthenticatedUser = Depends(_READ_ROLES),
):
    """
    Returns observational telecom provider reliability metrics.
    Cannot operate circuit breakers or dispatch calls.
    """
    corr_id = f"corr_prov_{uuid.uuid4().hex[:8]}"
    telemetry = await telemetry_service.get_telemetry_snapshot(correlation_id=corr_id)

    explained_providers = {}
    circuits = {}
    any_open = False
    any_degraded = False

    for name, stats in telemetry.providers.items():
        explained = ProviderExplainer.explain_provider_health(stats)
        explained_providers[name] = explained
        circuits[name] = stats.circuit_state
        if stats.circuit_state == "OPEN":
            any_open = True
        elif not explained["is_healthy"]:
            any_degraded = True

    overall = "HEALTHY"
    if any_open:
        overall = "CRITICAL"
    elif any_degraded:
        overall = "DEGRADED"

    return ProviderHealthResponse(
        providers=explained_providers,
        circuit_states=circuits,
        overall_provider_health=overall,
        timestamp=datetime.now(timezone.utc),
    )


@router.get(
    "/safety-audit",
    response_model=SafetyAuditResponse,
    summary="Independently audit safety invariant compliance",
)
async def get_safety_audit(
    campaign_id: Optional[int] = Query(None, description="Optional campaign filter"),
    orchestrator: SupervisoryOrchestrator = Depends(get_supervisory_orchestrator),
    _user: AuthenticatedUser = Depends(_READ_ROLES),
):
    """
    Executes independent audit across safety invariants.
    Read-only: cannot change safety decisions or modify campaign dialing states.
    """
    corr_id = f"corr_safe_{uuid.uuid4().hex[:8]}"
    report = await orchestrator.run_assessment(campaign_id=campaign_id, correlation_id=corr_id)
    safety_agent_result = report.agent_results.get("SafetyAuditAgent")

    findings = []
    recommendations = []
    status_str = "HEALTHY"

    if safety_agent_result:
        status_str = safety_agent_result.status.value
        findings = [FindingSchema.model_validate(f) for f in safety_agent_result.findings]
        recommendations = [RecommendationSchema.model_validate(r) for r in safety_agent_result.recommendations]

    return SafetyAuditResponse(
        overall_status=status_str,
        invariants_audited=[
            "OVERDIAL_CEILING_CHECK",
            "STALE_HEARTBEAT_EXCLUSION",
            "SAFETY_REJECTION_COMPLIANCE",
            "ORPHAN_CALL_OCCUPANCY",
        ],
        findings=findings,
        recommendations=recommendations,
        timestamp=datetime.now(timezone.utc),
        correlation_id=corr_id,
    )
