"""Pydantic response schemas for read-only supervisory endpoints."""
from datetime import datetime
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, ConfigDict, Field


class FindingSchema(BaseModel):
    code: str
    title: str
    description: str
    severity: str
    evidence: Dict[str, Any]
    is_actionable: bool = True

    model_config = ConfigDict(from_attributes=True)


class RecommendationSchema(BaseModel):
    recommendation_id: str
    finding_code: str
    title: str
    rationale: str
    suggested_next_step: str
    severity: str
    is_executable: bool = False  # Strictly False (advisory only)

    model_config = ConfigDict(from_attributes=True)


class SupervisoryResultSchema(BaseModel):
    agent_name: str
    campaign_id: Optional[int]
    evaluated_at: datetime
    status: str
    findings: List[FindingSchema]
    evidence: Dict[str, Any]
    recommendations: List[RecommendationSchema]
    confidence: float
    correlation_id: str
    is_telemetry_complete: bool

    model_config = ConfigDict(from_attributes=True)


class AnomalyAlertSchema(BaseModel):
    alert_id: str
    campaign_id: Optional[int]
    source_agent: str
    anomaly_type: str
    severity: str
    summary: str
    evidence: Dict[str, Any]
    detected_at: datetime
    correlation_id: str
    status: str
    resolved_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)


class ConsolidatedReportResponse(BaseModel):
    report_id: str
    campaign_id: Optional[int]
    timestamp: datetime
    overall_status: str
    agent_results: Dict[str, SupervisoryResultSchema]
    active_alerts: List[AnomalyAlertSchema]
    correlation_id: str
    is_complete: bool
    degraded_reasons: List[str]

    model_config = ConfigDict(from_attributes=True)


class SystemSupervisionStatusResponse(BaseModel):
    overall_status: str
    active_alerts_count: int
    unresolved_calls_count: int
    quarantined_agents_count: int
    evaluated_at: datetime
    correlation_id: str

    model_config = ConfigDict(from_attributes=True)


class ProviderHealthResponse(BaseModel):
    providers: Dict[str, Dict[str, Any]]
    circuit_states: Dict[str, str]
    overall_provider_health: str
    timestamp: datetime

    model_config = ConfigDict(from_attributes=True)


class ReconciliationSupervisionResponse(BaseModel):
    unresolved_count: int
    quarantined_agents_count: int
    under_reconciliation_borrowers_count: int
    oldest_unresolved_seconds: float
    cases: List[Dict[str, Any]]
    recommendations: List[RecommendationSchema]
    timestamp: datetime

    model_config = ConfigDict(from_attributes=True)


class SafetyAuditResponse(BaseModel):
    overall_status: str
    invariants_audited: List[str]
    findings: List[FindingSchema]
    recommendations: List[RecommendationSchema]
    timestamp: datetime
    correlation_id: str

    model_config = ConfigDict(from_attributes=True)
