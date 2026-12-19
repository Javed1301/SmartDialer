"""Read-only telemetry snapshot interface and query service."""
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import and_, desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smartdialer.domain.enums import AgentStatus, BorrowerStatus, CallStatus
from smartdialer.domain.models import (
    Agent,
    Borrower,
    CallRecord,
    Campaign,
    PacingDecisionRecord,
    ProviderEventRecord,
    SafetyDecisionRecord,
)
from smartdialer.infrastructure.providers.registry import TelecomProviderRegistry
from smartdialer.infrastructure.recovery.circuit_breaker import CircuitBreakerRegistry

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CampaignTelemetrySnapshot:
    """Read-only snapshot of campaign configuration and status."""
    campaign_id: int
    name: str
    status: str
    dialing_mode: str
    max_concurrent_calls: int
    target_abandonment_rate: float
    max_attempts_per_borrower: int
    created_at: datetime


@dataclass(frozen=True)
class AgentTelemetrySnapshot:
    """Read-only snapshot of agent pool capacity and distribution."""
    total_count: int
    available_count: int
    connected_count: int
    reserved_count: int
    dialing_count: int
    wrap_up_count: int
    paused_count: int
    offline_count: int
    quarantined_count: int  # AGENT_OCCUPANCY_UNKNOWN
    stale_heartbeat_count: int  # Available agents with heartbeat > 45s ago


@dataclass(frozen=True)
class CallTelemetrySnapshot:
    """Read-only snapshot of call lifecycle counts and active concurrency."""
    total_count: int
    queued_count: int
    initiated_count: int
    ringing_count: int
    answered_count: int
    completed_count: int
    failed_count: int
    cancelled_count: int
    reconciliation_required_count: int
    reconciliation_escalated_count: int
    submission_unknown_count: int
    active_calls_count: int  # INITIATED, RINGING, ANSWERED


@dataclass(frozen=True)
class PacingTelemetrySnapshot:
    """Read-only snapshot of pacing engine proposals and calculation breakdown."""
    latest_proposed_calls: int
    ewma_answer_rate: float
    ewma_talk_time: float
    sample_count: int
    consecutive_zero_proposals: int
    recent_proposals: List[Dict[str, Any]] = field(default_factory=list)
    breakdown_snapshot: Optional[Dict[str, Any]] = None


@dataclass(frozen=True)
class SafetyTelemetrySnapshot:
    """Read-only snapshot of safety controller decisions."""
    latest_decision: str
    latest_approved_calls: int
    latest_requested_calls: int
    latest_reason: str
    recent_rejections_count: int
    recent_fallbacks_count: int
    availability_drop_rate: float
    circuit_state: str
    recent_decisions: List[Dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class ProviderStatsSnapshot:
    """Read-only metrics for a single telecom provider."""
    provider_name: str
    latency_ms: float
    error_rate: float
    circuit_state: str
    consecutive_failures: int
    timeout_count: int
    open_transitions_count: int


@dataclass(frozen=True)
class EventProcessingTelemetrySnapshot:
    """Read-only snapshot of webhook and carrier event processing state."""
    pending_count: int
    processing_count: int
    failed_count: int
    oldest_pending_age_seconds: float
    oldest_processing_age_seconds: float


@dataclass(frozen=True)
class UnresolvedCaseSnapshot:
    """Anonymized case summary of an unresolved call requiring reconciliation."""
    call_id: int
    provider_name: str
    call_status: str
    agent_id: Optional[int]
    agent_status: Optional[str]
    borrower_id: int
    borrower_status: str
    age_seconds: float
    failure_reason: Optional[str]
    is_escalated: bool


@dataclass(frozen=True)
class ReconciliationTelemetrySnapshot:
    """Read-only snapshot of reconciliation workload and unresolved calls."""
    unresolved_count: int
    quarantined_agents_count: int
    under_reconciliation_borrowers_count: int
    oldest_unresolved_seconds: float
    unresolved_cases: List[UnresolvedCaseSnapshot] = field(default_factory=list)


@dataclass(frozen=True)
class TelemetrySnapshot:
    """
    Consolidated, immutable telemetry snapshot delivered to supervisory agents.
    Excludes all sensitive borrower PII, authentication secrets, and writable sessions.
    """
    campaign: Optional[CampaignTelemetrySnapshot]
    agents: AgentTelemetrySnapshot
    calls: CallTelemetrySnapshot
    pacing: PacingTelemetrySnapshot
    safety: SafetyTelemetrySnapshot
    providers: Dict[str, ProviderStatsSnapshot]
    events: EventProcessingTelemetrySnapshot
    reconciliation: ReconciliationTelemetrySnapshot
    is_complete: bool
    missing_fields: List[str]
    observed_at: datetime
    correlation_id: str

    @classmethod
    def empty(cls, correlation_id: Optional[str] = None) -> "TelemetrySnapshot":
        """Generate an empty/incomplete snapshot representing missing telemetry."""
        now = datetime.now(timezone.utc)
        corr_id = correlation_id or f"corr_{uuid.uuid4().hex[:12]}"
        return cls(
            campaign=None,
            agents=AgentTelemetrySnapshot(0, 0, 0, 0, 0, 0, 0, 0, 0, 0),
            calls=CallTelemetrySnapshot(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0),
            pacing=PacingTelemetrySnapshot(0, 0.20, 120.0, 0, 0),
            safety=SafetyTelemetrySnapshot("UNKNOWN", 0, 0, "No telemetry", 0, 0, 0.0, "UNKNOWN"),
            providers={},
            events=EventProcessingTelemetrySnapshot(0, 0, 0, 0.0, 0.0),
            reconciliation=ReconciliationTelemetrySnapshot(0, 0, 0, 0.0, []),
            is_complete=False,
            missing_fields=["campaign", "agents", "calls", "pacing", "safety", "providers", "events", "reconciliation"],
            observed_at=now,
            correlation_id=corr_id,
        )


class ReadOnlyTelemetryService:
    """
    Read-only query service enforcing strict non-bypassable telemetry boundaries.
    Executes bounded SELECT queries; never executes mutations or exposes ORM sessions.
    """
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        provider_registry: Optional[TelecomProviderRegistry] = None,
        circuit_breaker_registry: Optional[CircuitBreakerRegistry] = None,
    ):
        self._session_factory = session_factory
        self._provider_registry = provider_registry
        self._circuit_breaker_registry = circuit_breaker_registry

    async def get_telemetry_snapshot(
        self,
        campaign_id: Optional[int] = None,
        correlation_id: Optional[str] = None,
        history_window_minutes: int = 15,
    ) -> TelemetrySnapshot:
        """
        Query and construct an immutable TelemetrySnapshot.
        Gracefully catches query errors, explicitly marking incomplete telemetry.
        """
        now = datetime.now(timezone.utc)
        corr_id = correlation_id or f"corr_{uuid.uuid4().hex[:12]}"
        missing: List[str] = []

        campaign_snap: Optional[CampaignTelemetrySnapshot] = None
        agent_snap = AgentTelemetrySnapshot(0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
        call_snap = CallTelemetrySnapshot(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
        pacing_snap = PacingTelemetrySnapshot(0, 0.20, 120.0, 0, 0)
        safety_snap = SafetyTelemetrySnapshot("UNKNOWN", 0, 0, "No data", 0, 0, 0.0, "UNKNOWN")
        provider_stats: Dict[str, ProviderStatsSnapshot] = {}
        events_snap = EventProcessingTelemetrySnapshot(0, 0, 0, 0.0, 0.0)
        recon_snap = ReconciliationTelemetrySnapshot(0, 0, 0, 0.0, [])

        try:
            async with self._session_factory() as session:
                # 1. Campaign Snapshot
                if campaign_id is not None:
                    camp_stmt = select(Campaign).where(Campaign.id == campaign_id)
                    camp_res = await session.execute(camp_stmt)
                    camp = camp_res.scalar_one_or_none()
                    if camp:
                        campaign_snap = CampaignTelemetrySnapshot(
                            campaign_id=camp.id,
                            name=camp.name,
                            status=camp.status,
                            dialing_mode=camp.dialing_mode,
                            max_concurrent_calls=camp.max_concurrent_calls,
                            target_abandonment_rate=camp.target_abandonment_rate,
                            max_attempts_per_borrower=camp.max_attempts_per_borrower,
                            created_at=camp.created_at,
                        )
                    else:
                        missing.append(f"campaign_{campaign_id}_not_found")
                else:
                    missing.append("campaign_id_unspecified")

                # 2. Agent Telemetry (bounded to campaign if specified)
                try:
                    agent_filter = []
                    if campaign_id is not None:
                        agent_filter.append(Agent.campaign_id == campaign_id)

                    agent_counts_stmt = (
                        select(Agent.status, func.count(Agent.id))
                        .where(and_(*agent_filter) if agent_filter else True)
                        .group_by(Agent.status)
                    )
                    agent_counts_res = await session.execute(agent_counts_stmt)
                    status_counts = dict(agent_counts_res.all())

                    # Check stale heartbeats (available agents where last_heartbeat_at < now - 45s)
                    stale_cutoff = now - timedelta(seconds=45)
                    stale_stmt = select(func.count(Agent.id)).where(
                        Agent.status == AgentStatus.AVAILABLE.value,
                        or_(Agent.last_heartbeat_at.is_(None), Agent.last_heartbeat_at < stale_cutoff),
                        *(agent_filter),
                    )
                    stale_res = await session.execute(stale_stmt)
                    stale_count = stale_res.scalar_one() or 0

                    total_agents = sum(status_counts.values())
                    agent_snap = AgentTelemetrySnapshot(
                        total_count=total_agents,
                        available_count=status_counts.get(AgentStatus.AVAILABLE.value, 0),
                        connected_count=status_counts.get(AgentStatus.CONNECTED.value, 0),
                        reserved_count=status_counts.get(AgentStatus.RESERVED.value, 0),
                        dialing_count=status_counts.get(AgentStatus.DIALING.value, 0),
                        wrap_up_count=status_counts.get(AgentStatus.WRAP_UP.value, 0),
                        paused_count=status_counts.get(AgentStatus.PAUSED.value, 0),
                        offline_count=status_counts.get(AgentStatus.OFFLINE.value, 0),
                        quarantined_count=status_counts.get(AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value, 0),
                        stale_heartbeat_count=stale_count,
                    )
                except Exception as e:
                    logger.warning(f"Error querying agent telemetry: {e}")
                    missing.append("agents")

                # 3. Call Lifecycle Telemetry
                try:
                    call_filter = []
                    if campaign_id is not None:
                        call_filter.append(CallRecord.campaign_id == campaign_id)

                    call_counts_stmt = (
                        select(CallRecord.status, func.count(CallRecord.id))
                        .where(and_(*call_filter) if call_filter else True)
                        .group_by(CallRecord.status)
                    )
                    call_counts_res = await session.execute(call_counts_stmt)
                    c_counts = dict(call_counts_res.all())

                    active_count = (
                        c_counts.get(CallStatus.INITIATED.value, 0)
                        + c_counts.get(CallStatus.RINGING.value, 0)
                        + c_counts.get(CallStatus.ANSWERED.value, 0)
                    )

                    call_snap = CallTelemetrySnapshot(
                        total_count=sum(c_counts.values()),
                        queued_count=c_counts.get(CallStatus.QUEUED.value, 0),
                        initiated_count=c_counts.get(CallStatus.INITIATED.value, 0),
                        ringing_count=c_counts.get(CallStatus.RINGING.value, 0),
                        answered_count=c_counts.get(CallStatus.ANSWERED.value, 0),
                        completed_count=c_counts.get(CallStatus.COMPLETED.value, 0),
                        failed_count=c_counts.get(CallStatus.FAILED.value, 0),
                        cancelled_count=c_counts.get(CallStatus.CANCELLED.value, 0),
                        reconciliation_required_count=c_counts.get(CallStatus.RECONCILIATION_REQUIRED.value, 0),
                        reconciliation_escalated_count=c_counts.get(CallStatus.RECONCILIATION_ESCALATED.value, 0),
                        submission_unknown_count=c_counts.get(CallStatus.SUBMISSION_UNKNOWN.value, 0),
                        active_calls_count=active_count,
                    )
                except Exception as e:
                    logger.warning(f"Error querying call telemetry: {e}")
                    missing.append("calls")

                # 4. Pacing Telemetry
                try:
                    pacing_filter = []
                    if campaign_id is not None:
                        pacing_filter.append(PacingDecisionRecord.campaign_id == campaign_id)

                    pacing_stmt = (
                        select(PacingDecisionRecord)
                        .where(and_(*pacing_filter) if pacing_filter else True)
                        .order_by(desc(PacingDecisionRecord.id))
                        .limit(10)
                    )
                    pacing_res = await session.execute(pacing_stmt)
                    recent_pacing = list(pacing_res.scalars().all())

                    latest_proposed = 0
                    ewma_ans = 0.20
                    ewma_talk = 120.0
                    consec_zero = 0

                    if recent_pacing:
                        latest_proposed = recent_pacing[0].proposed_calls
                        ewma_ans = recent_pacing[0].ewma_answer_rate
                        ewma_talk = recent_pacing[0].ewma_talk_time
                        for rec in recent_pacing:
                            if rec.proposed_calls == 0:
                                consec_zero += 1
                            else:
                                break

                    pacing_snap = PacingTelemetrySnapshot(
                        latest_proposed_calls=latest_proposed,
                        ewma_answer_rate=ewma_ans,
                        ewma_talk_time=ewma_talk,
                        sample_count=len(recent_pacing),
                        consecutive_zero_proposals=consec_zero,
                        recent_proposals=[
                            {
                                "id": p.id,
                                "proposed_calls": p.proposed_calls,
                                "available_agents": p.available_agents,
                                "active_calls": p.active_calls,
                                "ewma_answer_rate": p.ewma_answer_rate,
                                "ewma_talk_time": p.ewma_talk_time,
                                "created_at": p.created_at.isoformat() if p.created_at else None,
                            }
                            for p in recent_pacing
                        ],
                    )
                except Exception as e:
                    logger.warning(f"Error querying pacing telemetry: {e}")
                    missing.append("pacing")

                # 5. Safety Telemetry
                try:
                    safety_filter = []
                    if campaign_id is not None:
                        safety_filter.append(SafetyDecisionRecord.campaign_id == campaign_id)

                    safety_stmt = (
                        select(SafetyDecisionRecord)
                        .where(and_(*safety_filter) if safety_filter else True)
                        .order_by(desc(SafetyDecisionRecord.id))
                        .limit(10)
                    )
                    safety_res = await session.execute(safety_stmt)
                    recent_safety = list(safety_res.scalars().all())

                    rejections = sum(1 for s in recent_safety if s.decision == "REJECT")
                    fallbacks = sum(1 for s in recent_safety if s.decision == "PROGRESSIVE_FALLBACK")

                    latest_dec = "UNKNOWN"
                    approved_calls = 0
                    requested_calls = 0
                    reason_str = "No recent safety records"
                    drop_rate = 0.0
                    circuit_st = "CLOSED"

                    if recent_safety:
                        lat = recent_safety[0]
                        latest_dec = lat.decision
                        approved_calls = lat.approved_calls
                        requested_calls = lat.requested_calls
                        reason_str = lat.reason

                    if self._circuit_breaker_registry:
                        cb = self._circuit_breaker_registry.get("mock_a")
                        circuit_st = cb.state.value if cb else "CLOSED"

                    safety_snap = SafetyTelemetrySnapshot(
                        latest_decision=latest_dec,
                        latest_approved_calls=approved_calls,
                        latest_requested_calls=requested_calls,
                        latest_reason=reason_str,
                        recent_rejections_count=rejections,
                        recent_fallbacks_count=fallbacks,
                        availability_drop_rate=drop_rate,
                        circuit_state=circuit_st,
                        recent_decisions=[
                            {
                                "id": s.id,
                                "decision": s.decision,
                                "requested_calls": s.requested_calls,
                                "approved_calls": s.approved_calls,
                                "reason": s.reason,
                                "available_agents": s.available_agents,
                                "ringing_calls": s.ringing_calls,
                                "created_at": s.created_at.isoformat() if s.created_at else None,
                            }
                            for s in recent_safety
                        ],
                    )
                except Exception as e:
                    logger.warning(f"Error querying safety telemetry: {e}")
                    missing.append("safety")

                # 6. Event Processing Backlog Telemetry
                try:
                    evt_counts_stmt = (
                        select(ProviderEventRecord.status, func.count(ProviderEventRecord.id))
                        .group_by(ProviderEventRecord.status)
                    )
                    evt_counts_res = await session.execute(evt_counts_stmt)
                    e_counts = dict(evt_counts_res.all())

                    oldest_pending_stmt = (
                        select(func.min(ProviderEventRecord.received_at))
                        .where(ProviderEventRecord.status == "PENDING")
                    )
                    oldest_pending_res = await session.execute(oldest_pending_stmt)
                    oldest_p_dt = oldest_pending_res.scalar_one_or_none()
                    oldest_pending_age = (now - oldest_p_dt).total_seconds() if oldest_p_dt else 0.0

                    oldest_proc_stmt = (
                        select(func.min(ProviderEventRecord.received_at))
                        .where(ProviderEventRecord.status == "PROCESSING")
                    )
                    oldest_proc_res = await session.execute(oldest_proc_stmt)
                    oldest_proc_dt = oldest_proc_res.scalar_one_or_none()
                    oldest_proc_age = (now - oldest_proc_dt).total_seconds() if oldest_proc_dt else 0.0

                    events_snap = EventProcessingTelemetrySnapshot(
                        pending_count=e_counts.get("PENDING", 0),
                        processing_count=e_counts.get("PROCESSING", 0),
                        failed_count=e_counts.get("FAILED", 0),
                        oldest_pending_age_seconds=max(0.0, oldest_pending_age),
                        oldest_processing_age_seconds=max(0.0, oldest_proc_age),
                    )
                except Exception as e:
                    logger.warning(f"Error querying event backlog: {e}")
                    missing.append("events")

                # 7. Reconciliation Telemetry & Unresolved Cases
                try:
                    unresolved_statuses = [
                        CallStatus.RECONCILIATION_REQUIRED.value,
                        CallStatus.RECONCILIATION_ESCALATED.value,
                        CallStatus.SUBMISSION_UNKNOWN.value,
                        CallStatus.CANCEL_REQUESTED.value,
                    ]
                    recon_stmt = (
                        select(
                            CallRecord.id,
                            CallRecord.provider_name,
                            CallRecord.status,
                            CallRecord.agent_id,
                            CallRecord.borrower_id,
                            CallRecord.dispatched_at,
                            CallRecord.created_at,
                            CallRecord.failure_reason,
                            Agent.status.label("agent_status"),
                            Borrower.status.label("borrower_status"),
                        )
                        .outerjoin(Agent, CallRecord.agent_id == Agent.id)
                        .outerjoin(Borrower, CallRecord.borrower_id == Borrower.id)
                        .where(
                            CallRecord.status.in_(unresolved_statuses),
                            *(call_filter),
                        )
                        .order_by(CallRecord.created_at.asc())
                        .limit(50)
                    )
                    recon_res = await session.execute(recon_stmt)
                    rows = recon_res.all()

                    unresolved_cases: List[UnresolvedCaseSnapshot] = []
                    max_age = 0.0
                    for row in rows:
                        ref_time = row.dispatched_at or row.created_at or now
                        age = max(0.0, (now - ref_time).total_seconds())
                        if age > max_age:
                            max_age = age
                        unresolved_cases.append(
                            UnresolvedCaseSnapshot(
                                call_id=row.id,
                                provider_name=row.provider_name or "unknown",
                                call_status=row.status,
                                agent_id=row.agent_id,
                                agent_status=row.agent_status,
                                borrower_id=row.borrower_id,
                                borrower_status=row.borrower_status or "UNKNOWN",
                                age_seconds=age,
                                failure_reason=row.failure_reason,
                                is_escalated=(row.status == CallStatus.RECONCILIATION_ESCALATED.value),
                            )
                        )

                    # Count quarantined agents and borrowers under reconciliation
                    q_agents_stmt = select(func.count(Agent.id)).where(
                        Agent.status == AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value,
                        *(agent_filter),
                    )
                    q_agents_res = await session.execute(q_agents_stmt)
                    q_agents_count = q_agents_res.scalar_one() or 0

                    b_recon_stmt = select(func.count(Borrower.id)).where(
                        Borrower.status == BorrowerStatus.UNDER_RECONCILIATION.value,
                        *( [Borrower.campaign_id == campaign_id] if campaign_id is not None else [] ),
                    )
                    b_recon_res = await session.execute(b_recon_stmt)
                    b_recon_count = b_recon_res.scalar_one() or 0

                    recon_snap = ReconciliationTelemetrySnapshot(
                        unresolved_count=len(unresolved_cases),
                        quarantined_agents_count=q_agents_count,
                        under_reconciliation_borrowers_count=b_recon_count,
                        oldest_unresolved_seconds=max_age,
                        unresolved_cases=unresolved_cases,
                    )
                except Exception as e:
                    logger.warning(f"Error querying reconciliation telemetry: {e}")
                    missing.append("reconciliation")

        except Exception as global_exc:
            logger.error(f"Global error querying telemetry snapshot: {global_exc}")
            missing.append(f"global_db_error: {str(global_exc)}")

        # 8. Provider Telemetry (from ProviderRegistry and CircuitBreakerRegistry)
        if self._provider_registry:
            for prov_name in self._provider_registry.list_providers():
                lat = 50.0
                err_rate = 0.0
                cb_state = "CLOSED"
                consec_fail = 0
                timeouts = 0
                open_trans = 0

                if self._circuit_breaker_registry:
                    cb = self._circuit_breaker_registry.get(prov_name)
                    if cb:
                        cb_state = cb.state.value
                        consec_fail = getattr(cb, "_consecutive_failures", 0)
                        # compute error rate from window if available
                        if hasattr(cb, "get_metrics"):
                            m = cb.get_metrics()
                            err_rate = m.get("failure_rate", 0.0)
                            consec_fail = m.get("consecutive_failures", consec_fail)
                            open_trans = m.get("trip_count", 0)
                            timeouts = m.get("timeout_count", 0)

                provider_stats[prov_name] = ProviderStatsSnapshot(
                    provider_name=prov_name,
                    latency_ms=lat,
                    error_rate=err_rate,
                    circuit_state=cb_state,
                    consecutive_failures=consec_fail,
                    timeout_count=timeouts,
                    open_transitions_count=open_trans,
                )
        else:
            missing.append("provider_registry_missing")

        is_complete = (len(missing) == 0)

        return TelemetrySnapshot(
            campaign=campaign_snap,
            agents=agent_snap,
            calls=call_snap,
            pacing=pacing_snap,
            safety=safety_snap,
            providers=provider_stats,
            events=events_snap,
            reconciliation=recon_snap,
            is_complete=is_complete,
            missing_fields=missing,
            observed_at=now,
            correlation_id=corr_id,
        )
