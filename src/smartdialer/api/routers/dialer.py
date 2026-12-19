"""Dialer execution and monitoring router."""
from datetime import datetime, timezone
import logging
from typing import Dict, Any, List

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from smartdialer.api.dependencies import (
    get_db_session,
    get_drift_monitor,
    get_ml_predictor,
    get_pacing_engine,
    get_rate_limiter,
    get_safety_controller,
    get_call_allocator,
    get_recovery_service,
)
from smartdialer.api.schemas.dialer import DialerRunRequest, DialerRunResponse, DialerStatusResponse
from smartdialer.core.config import Settings, get_settings
from smartdialer.core.security import AuthenticatedUser, UserRole, require_roles
from smartdialer.infrastructure.redis import RedisRateLimiter
from smartdialer.metrics.registry import CALLS_ALLOCATED_TOTAL, DIALER_CYCLES_TOTAL
from smartdialer.ml import AnswerProbabilityPredictor, DriftMonitor
from smartdialer.ml.feedback import infer_campaign_features, log_ml_prediction
from smartdialer.domain.enums import (
    CampaignStatus,
    AgentStatus,
    CallStatus,
    DialingMode,
    SafetyDecisionType,
    ACTIVE_CALL_STATUSES,
)
from smartdialer.domain.models import Campaign, Agent, CallRecord
from smartdialer.application.pacing.engine import PredictivePacingEngine
from smartdialer.application.pacing.models import PacingTelemetry
from smartdialer.application.safety.controller import SafetyController
from smartdialer.application.allocation.allocator import CallAllocator
from smartdialer.infrastructure.recovery.recovery_service import RecoveryService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/dialer", tags=["Dialer"])

_WRITE_ROLES = require_roles(UserRole.ADMIN, UserRole.SUPERVISOR)
_READ_ROLES = require_roles(UserRole.ADMIN, UserRole.SUPERVISOR, UserRole.VIEWER)


@router.post("/run", response_model=DialerRunResponse)
async def run_dialer_cycle(
    request: DialerRunRequest,
    session: AsyncSession = Depends(get_db_session),
    pacing_engine: PredictivePacingEngine = Depends(get_pacing_engine),
    safety_controller: SafetyController = Depends(get_safety_controller),
    call_allocator: CallAllocator = Depends(get_call_allocator),
    rate_limiter: RedisRateLimiter = Depends(get_rate_limiter),
    ml_predictor: AnswerProbabilityPredictor = Depends(get_ml_predictor),
    drift_monitor: DriftMonitor = Depends(get_drift_monitor),
    settings: Settings = Depends(get_settings),
    user: AuthenticatedUser = Depends(_WRITE_ROLES),
) -> DialerRunResponse:
    """
    Execute a single dialing cycle:
    Pacing Proposal -> Independent Safety Gate -> Atomic Allocation.
    """
    if settings.rate_limit_enabled:
        rl = await rate_limiter.check(
            route="dialer_run",
            client_key=f"{user.username}:camp_{request.campaign_id}",
            limit=settings.rate_limit_dialer_per_minute,
            window_seconds=60,
        )
        if not rl.allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Rate limit exceeded for dialer cycle execution.",
                headers={"Retry-After": str(rl.retry_after_seconds)},
            )
    now = datetime.now(timezone.utc)

    # 1. Verify Campaign
    campaign = (
        await session.execute(
            select(Campaign).where(Campaign.id == request.campaign_id)
        )
    ).scalar_one_or_none()
    if not campaign:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Campaign {request.campaign_id} not found.",
        )

    # 2. Build Authoritative State and Evaluate Safety
    state = await safety_controller.build_authoritative_state(
        session=session,
        campaign=campaign,
        now=now,
    )

    total_active = state.ringing_calls + state.initiated_calls + state.connected_agents

    # Evaluate ML answer probability (with drift-gated EWMA fallback)
    drift = await drift_monitor.evaluate_drift(
        session=session,
        campaign_id=campaign.id,
        metadata=ml_predictor.metadata,
    )
    ml_features = infer_campaign_features(campaign=campaign, now=now, ewma_answer_rate=0.20)
    ml_pred = ml_predictor.predict(
        features=ml_features,
        ewma_answer_rate=0.20,
        drift_detected=drift.is_drifted,
        drift_reason=drift.reason,
    )

    telemetry = PacingTelemetry(
        campaign_id=campaign.id,
        available_agents=state.available_agents,
        connected_agents=state.connected_agents,
        ringing_calls=state.ringing_calls,
        initiated_calls=state.initiated_calls,
        ewma_answer_rate=ml_pred.effective_answer_rate,
        campaign_max_concurrent=campaign.max_concurrent_calls,
        target_abandonment_rate=campaign.target_abandonment_rate,
    )
    raw_proposal = pacing_engine.calculate_proposal(telemetry)
    from dataclasses import replace
    raw_proposal = replace(
        raw_proposal,
        prediction_source=ml_pred.used_source,
        fallback_reason=ml_pred.fallback_reason,
    )

    # Wire optional per-cycle overdial_multiplier strictly as an upper cap
    # on the advisory pacing proposal; SafetyController ALWAYS remains authoritative.
    if request.overdial_multiplier is not None:
        from dataclasses import replace
        import math

        if request.overdial_multiplier < 1.0:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="overdial_multiplier must be >= 1.0.",
            )
        override_cap = int(math.floor(state.available_agents * request.overdial_multiplier))
        if raw_proposal.proposed_calls > override_cap:
            raw_proposal = replace(
                raw_proposal,
                proposed_calls=max(0, override_cap),
                limiting_factors=list(raw_proposal.limiting_factors) + ["OVERDIAL_MULTIPLIER_OVERRIDE_CAP"],
            )

    if campaign.dialing_mode == DialingMode.PROGRESSIVE.value:
        # Strict Progressive mode: clamp to available agents
        headroom = max(0, campaign.max_concurrent_calls - total_active)
        prog_cap = min(state.available_agents, headroom)
        from dataclasses import replace
        proposal = replace(raw_proposal, proposed_calls=min(raw_proposal.proposed_calls, prog_cap))
    else:
        proposal = raw_proposal

    # 3. Independent Safety Authorization Gate & Audit Persistence
    safety_decision = await safety_controller.evaluate_and_authorize(
        session=session,
        proposal=proposal,
        campaign=campaign,
    )
    await session.commit()

    allocated_call_ids: List[int] = []
    allocated_count = 0

    # 4. Atomic Allocation if Authorized
    if safety_decision.is_authorized and safety_decision.approved_calls > 0:
        alloc_results = await call_allocator.allocate_batch(
            campaign_id=campaign.id,
            count=safety_decision.approved_calls,
            now=now,
        )
        successful_allocs = [c for c in alloc_results if getattr(c, "success", False)]
        allocated_count = len(successful_allocs)
        allocated_call_ids = [c.call_id for c in successful_allocs if getattr(c, "call_id", None) is not None]

    DIALER_CYCLES_TOTAL.labels(decision=safety_decision.decision.value).inc()
    if allocated_count > 0:
        CALLS_ALLOCATED_TOTAL.labels(campaign_id=str(campaign.id)).inc(allocated_count)

    await log_ml_prediction(
        session=session,
        campaign_id=campaign.id,
        result=ml_pred,
        call_ids=allocated_call_ids,
    )

    return DialerRunResponse(
        campaign_id=campaign.id,
        decision=safety_decision.decision,
        proposed_calls=safety_decision.requested_calls,
        authorized_calls=safety_decision.approved_calls,
        allocated_calls=allocated_count,
        available_agents=int(safety_decision.metrics_snapshot.get("available_agents", 0)),
        ringing_calls=int(safety_decision.metrics_snapshot.get("ringing_calls", 0)),
        reason=safety_decision.reason,
        decision_timestamp=safety_decision.evaluated_at,
        allocated_call_ids=allocated_call_ids,
    )


@router.get("/status", response_model=DialerStatusResponse)
async def get_dialer_status(
    session: AsyncSession = Depends(get_db_session),
    recovery_service: RecoveryService = Depends(get_recovery_service),
    _user: AuthenticatedUser = Depends(_READ_ROLES),
) -> DialerStatusResponse:
    """Get system-wide dialer health and occupancy metrics."""
    # Active campaigns count
    active_campaigns = (
        await session.execute(
            select(func.count(Campaign.id)).where(Campaign.status == CampaignStatus.ACTIVE.value)
        )
    ).scalar_one()

    # Agents total & available
    total_agents = (await session.execute(select(func.count(Agent.id)))).scalar_one()
    available_agents = (
        await session.execute(
            select(func.count(Agent.id)).where(Agent.status == AgentStatus.AVAILABLE.value)
        )
    ).scalar_one()

    # Active calls
    active_calls = (
        await session.execute(
            select(func.count(CallRecord.id)).where(CallRecord.status.in_(ACTIVE_CALL_STATUSES))
        )
    ).scalar_one()

    # Reconciliation calls
    reconciliation_calls = (
        await session.execute(
            select(func.count(CallRecord.id)).where(
                CallRecord.status.in_([
                    CallStatus.SUBMISSION_UNKNOWN.value,
                    CallStatus.CANCEL_REQUESTED.value,
                    CallStatus.RECONCILIATION_REQUIRED.value,
                    CallStatus.RECONCILIATION_ESCALATED.value,
                ])
            )
        )
    ).scalar_one()

    return DialerStatusResponse(
        status="OPERATIONAL",
        active_campaigns=active_campaigns,
        total_agents=total_agents,
        available_agents=available_agents,
        active_calls=active_calls,
        reconciliation_calls=reconciliation_calls,
        recovery_service_running=recovery_service.is_running,
    )
