"""Strictly read-only operational tools exposed to the LangGraph investigator."""
import json
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smartdialer.agentic.guardrails import sanitize_untrusted_text
from smartdialer.application.supervision.orchestrator import SupervisoryOrchestrator
from smartdialer.application.supervision.telemetry import ReadOnlyTelemetryService
from smartdialer.domain.models.agentic import AgentInvestigationRecord
from smartdialer.ml import AnswerProbabilityPredictor, DriftMonitor


class ReadOnlyAgentToolbox:
    """
    Bounded read-only tool suite.
    CRITICAL INVARIANT: Holds ZERO references to CallAllocator, ITelecomProvider,
    OutboxDispatcherService, or SafetyController mutation paths.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        telemetry_service: ReadOnlyTelemetryService,
        supervisory_orchestrator: SupervisoryOrchestrator,
        ml_predictor: AnswerProbabilityPredictor,
        drift_monitor: DriftMonitor,
    ):
        self._session_factory = session_factory
        self._telemetry_service = telemetry_service
        self._orchestrator = supervisory_orchestrator
        self._ml_predictor = ml_predictor
        self._drift_monitor = drift_monitor

    async def get_campaign_telemetry(
        self, campaign_id: Optional[int], correlation_id: str
    ) -> Dict[str, Any]:
        snap = await self._telemetry_service.get_telemetry_snapshot(
            campaign_id=campaign_id,
            correlation_id=correlation_id,
        )
        return {
            "is_complete": snap.is_complete,
            "missing_fields": list(snap.missing_fields),
            "campaign": (
                {
                    "campaign_id": snap.campaign.campaign_id,
                    "name": snap.campaign.name,
                    "status": snap.campaign.status,
                    "dialing_mode": snap.campaign.dialing_mode,
                    "max_concurrent_calls": snap.campaign.max_concurrent_calls,
                    "target_abandonment_rate": snap.campaign.target_abandonment_rate,
                }
                if snap.campaign
                else None
            ),
            "agents": {
                "total": snap.agents.total_count,
                "available": snap.agents.available_count,
                "connected": snap.agents.connected_count,
                "quarantined": snap.agents.quarantined_count,
                "stale_heartbeat": snap.agents.stale_heartbeat_count,
            },
            "calls": {
                "active": snap.calls.active_calls_count,
                "ringing": snap.calls.ringing_count,
                "answered": snap.calls.answered_count,
                "failed": snap.calls.failed_count,
            },
            "safety": {
                "latest_decision": snap.safety.latest_decision,
                "latest_reason": sanitize_untrusted_text(snap.safety.latest_reason or ""),
                "recent_rejections_count": snap.safety.recent_rejections_count,
            },
        }

    async def run_deterministic_supervisors(
        self, campaign_id: Optional[int], correlation_id: str
    ) -> Dict[str, Any]:
        report = await self._orchestrator.run_assessment(
            campaign_id=campaign_id,
            correlation_id=correlation_id,
        )
        findings: List[Dict[str, Any]] = []
        for agent_name, res in report.agent_results.items():
            for f in res.findings:
                findings.append(
                    {
                        "source_agent": agent_name,
                        "code": f.code,
                        "title": sanitize_untrusted_text(f.title),
                        "description": sanitize_untrusted_text(f.description),
                        "severity": f.severity.value if hasattr(f.severity, "value") else str(f.severity),
                    }
                )
        return {
            "overall_status": report.overall_status.value,
            "findings": findings,
            "is_complete": report.is_complete,
        }

    async def get_reconciliation_worklist(
        self, campaign_id: Optional[int], correlation_id: str
    ) -> List[Dict[str, Any]]:
        snap = await self._telemetry_service.get_telemetry_snapshot(
            campaign_id=campaign_id,
            correlation_id=correlation_id,
        )
        cases: List[Dict[str, Any]] = []
        for c in snap.reconciliation.unresolved_cases:
            cases.append(
                {
                    "call_id": c.call_id,
                    "provider_name": c.provider_name,
                    "call_status": c.call_status,
                    "agent_id": c.agent_id,
                    "agent_status": c.agent_status,
                    "age_seconds": round(c.age_seconds, 1),
                    "failure_reason": sanitize_untrusted_text(c.failure_reason or ""),
                    "is_escalated": c.is_escalated,
                }
            )
        return cases

    async def get_provider_health(self, correlation_id: str) -> Dict[str, Any]:
        snap = await self._telemetry_service.get_telemetry_snapshot(correlation_id=correlation_id)
        providers: Dict[str, Any] = {}
        circuit_states: Dict[str, str] = {}
        for name, st in snap.providers.items():
            circuit_states[name] = st.circuit_state
            providers[name] = {
                "circuit_state": st.circuit_state,
                "latency_ms": round(st.latency_ms, 2),
                "error_rate": round(st.error_rate, 4),
                "consecutive_failures": st.consecutive_failures,
                "timeout_count": st.timeout_count,
            }
        return {"providers": providers, "circuit_states": circuit_states}

    async def get_ml_drift_report(self, campaign_id: Optional[int]) -> Dict[str, Any]:
        async with self._session_factory() as session:
            drift = await self._drift_monitor.evaluate_drift(
                session=session,
                campaign_id=campaign_id,
                metadata=self._ml_predictor.metadata,
            )
        return {
            "model_ready": self._ml_predictor.is_model_ready,
            "model_version": self._ml_predictor.model_version,
            "is_drifted": drift.is_drifted,
            "reason": drift.reason,
            "resolved_sample_count": drift.resolved_sample_count,
            "rolling_brier_score": drift.rolling_brier_score,
            "baseline_brier_score": drift.baseline_brier_score,
            "calibration_gap": drift.calibration_gap,
            "max_psi": drift.max_psi,
        }

    async def get_prior_investigations(
        self, thread_id: str, limit: int = 5
    ) -> List[Dict[str, Any]]:
        async with self._session_factory() as session:
            rows = list(
                (
                    await session.execute(
                        select(AgentInvestigationRecord)
                        .where(AgentInvestigationRecord.thread_id == thread_id)
                        .order_by(AgentInvestigationRecord.id.desc())
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )
        return [
            {
                "investigation_id": r.investigation_id,
                "risk_level": r.risk_level,
                "disposition": r.disposition,
                "summary": r.summary,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
