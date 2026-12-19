"""Shared domain models and result contracts for the supervisory layer."""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional
import uuid

from smartdialer.application.supervision.alerts.models import AlertSeverity, AnomalyAlert


class SupervisoryStatus(str, Enum):
    """Overall status assessed by a supervisory agent or the orchestrator."""
    HEALTHY = "HEALTHY"
    WARNING = "WARNING"
    DEGRADED = "DEGRADED"
    CRITICAL = "CRITICAL"
    INCOMPLETE = "INCOMPLETE"


@dataclass(frozen=True)
class Finding:
    """
    Structured factual observation discovered during supervisory inspection.
    Purely descriptive with verifiable evidence; contains no commands or mutations.
    """
    code: str
    title: str
    description: str
    severity: AlertSeverity
    evidence: Dict[str, Any]
    is_actionable: bool = True


@dataclass(frozen=True)
class Recommendation:
    """
    Advisory recommendation for human operations or manual investigation.
    Strictly non-executable: cannot be automatically dispatched or run as code.
    """
    recommendation_id: str
    finding_code: str
    title: str
    rationale: str
    suggested_next_step: str
    severity: AlertSeverity
    is_executable: bool = False  # Strict invariant: advisory only


@dataclass(frozen=True)
class SupervisoryResult:
    """
    Structured evaluation result produced by an individual supervisory agent.
    Immutable, validated snapshot with findings, evidence, and advisory recommendations.
    """
    agent_name: str
    campaign_id: Optional[int]
    evaluated_at: datetime
    status: SupervisoryStatus
    findings: List[Finding]
    evidence: Dict[str, Any]
    recommendations: List[Recommendation]
    confidence: float  # 0.0 to 1.0
    correlation_id: str
    is_telemetry_complete: bool = True

    @classmethod
    def empty(
        cls,
        agent_name: str,
        campaign_id: Optional[int],
        correlation_id: str,
        status: SupervisoryStatus = SupervisoryStatus.HEALTHY,
        confidence: float = 1.0,
    ) -> "SupervisoryResult":
        """Generate an empty/clean evaluation result."""
        return cls(
            agent_name=agent_name,
            campaign_id=campaign_id,
            evaluated_at=datetime.now(timezone.utc),
            status=status,
            findings=[],
            evidence={},
            recommendations=[],
            confidence=confidence,
            correlation_id=correlation_id,
            is_telemetry_complete=True,
        )


@dataclass(frozen=True)
class ConsolidatedSupervisoryReport:
    """
    Unified report aggregating all five supervisory agents and anomaly detections.
    Provides transparent explainability for human oversight.
    """
    report_id: str
    campaign_id: Optional[int]
    timestamp: datetime
    overall_status: SupervisoryStatus
    agent_results: Dict[str, SupervisoryResult]
    active_alerts: List[AnomalyAlert]
    correlation_id: str
    is_complete: bool
    degraded_reasons: List[str] = field(default_factory=list)
