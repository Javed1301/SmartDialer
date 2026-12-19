"""Continuous campaign scheduler strictly routed through PacingEngine -> SafetyController -> CallAllocator."""
import asyncio
import logging
from dataclasses import replace
from datetime import datetime, timezone
from typing import List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smartdialer.application.allocation.allocator import CallAllocator
from smartdialer.application.pacing.engine import PredictivePacingEngine
from smartdialer.application.pacing.models import PacingTelemetry
from smartdialer.application.safety.controller import SafetyController
from smartdialer.domain.enums import CampaignStatus, DialingMode
from smartdialer.domain.models import Campaign
from smartdialer.metrics.registry import (
    CALLS_ALLOCATED_TOTAL,
    DIALER_CYCLES_TOTAL,
    SCHEDULER_TICKS_TOTAL,
    WORKER_UP,
)
from smartdialer.ml import AnswerProbabilityPredictor, DriftMonitor
from smartdialer.ml.feedback import infer_campaign_features, log_ml_prediction

logger = logging.getLogger(__name__)


class CampaignSchedulerService:
    """
    Periodic scheduler executing one pacing-and-safety-gated cycle per ACTIVE campaign.

    Safety Invariant:
    Every cycle strictly executes:
        build_authoritative_state -> calculate_proposal -> evaluate_and_authorize -> allocate_batch
    The scheduler never bypasses SafetyController or dispatches calls directly.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        pacing_engine: PredictivePacingEngine,
        safety_controller: SafetyController,
        call_allocator: CallAllocator,
        ml_predictor: Optional[AnswerProbabilityPredictor] = None,
        drift_monitor: Optional[DriftMonitor] = None,
    ):
        self.session_factory = session_factory
        self.pacing_engine = pacing_engine
        self.safety_controller = safety_controller
        self.call_allocator = call_allocator
        self.ml_predictor = ml_predictor
        self.drift_monitor = drift_monitor
        self._running: bool = False
        self._task: Optional[asyncio.Task[None]] = None

    @property
    def is_running(self) -> bool:
        return self._running

    async def run_tick(self, now: Optional[datetime] = None) -> List[int]:
        """Run a single scheduling tick across all ACTIVE campaigns. Returns list of campaign IDs processed."""
        ts = now or datetime.now(timezone.utc)
        processed: List[int] = []

        async with self.session_factory() as session:
            campaigns = list(
                (
                    await session.execute(
                        select(Campaign)
                        .where(Campaign.status == CampaignStatus.ACTIVE.value)
                        .order_by(Campaign.id.asc())
                    )
                )
                .scalars()
                .all()
            )

            for campaign in campaigns:
                try:
                    state = await self.safety_controller.build_authoritative_state(
                        session=session,
                        campaign=campaign,
                        now=ts,
                    )
                    total_active = state.ringing_calls + state.initiated_calls + state.connected_agents

                    effective_ans_rate = 0.20
                    ml_pred = None
                    if self.ml_predictor is not None:
                        is_drifted = False
                        drift_reason = None
                        if self.drift_monitor is not None:
                            drift = await self.drift_monitor.evaluate_drift(
                                session=session,
                                campaign_id=campaign.id,
                                metadata=self.ml_predictor.metadata,
                            )
                            is_drifted = drift.is_drifted
                            drift_reason = drift.reason
                        feats = infer_campaign_features(campaign=campaign, now=ts, ewma_answer_rate=0.20)
                        ml_pred = self.ml_predictor.predict(
                            features=feats,
                            ewma_answer_rate=0.20,
                            drift_detected=is_drifted,
                            drift_reason=drift_reason,
                        )
                        effective_ans_rate = ml_pred.effective_answer_rate

                    telemetry = PacingTelemetry(
                        campaign_id=campaign.id,
                        available_agents=state.available_agents,
                        connected_agents=state.connected_agents,
                        ringing_calls=state.ringing_calls,
                        initiated_calls=state.initiated_calls,
                        ewma_answer_rate=effective_ans_rate,
                        campaign_max_concurrent=campaign.max_concurrent_calls,
                        target_abandonment_rate=campaign.target_abandonment_rate,
                    )
                    proposal = self.pacing_engine.calculate_proposal(telemetry)
                    if ml_pred is not None:
                        proposal = replace(
                            proposal,
                            prediction_source=ml_pred.used_source,
                            fallback_reason=ml_pred.fallback_reason,
                        )

                    if campaign.dialing_mode == DialingMode.PROGRESSIVE.value:
                        headroom = max(0, campaign.max_concurrent_calls - total_active)
                        prog_cap = min(state.available_agents, headroom)
                        proposal = replace(
                            proposal,
                            proposed_calls=min(proposal.proposed_calls, prog_cap),
                        )

                    safety_decision = await self.safety_controller.evaluate_and_authorize(
                        session=session,
                        proposal=proposal,
                        campaign=campaign,
                    )
                    await session.commit()

                    DIALER_CYCLES_TOTAL.labels(decision=safety_decision.decision.value).inc()

                    allocated_ids: List[int] = []
                    if safety_decision.is_authorized and safety_decision.approved_calls > 0:
                        results = await self.call_allocator.allocate_batch(
                            campaign_id=campaign.id,
                            count=safety_decision.approved_calls,
                            now=ts,
                        )
                        allocated_ids = [
                            r.call_id for r in results
                            if getattr(r, "success", False) and getattr(r, "call_id", None) is not None
                        ]
                        if allocated_ids:
                            CALLS_ALLOCATED_TOTAL.labels(campaign_id=str(campaign.id)).inc(len(allocated_ids))

                    if ml_pred is not None:
                        await log_ml_prediction(
                            session=session,
                            campaign_id=campaign.id,
                            result=ml_pred,
                            call_ids=allocated_ids,
                        )

                    processed.append(campaign.id)
                    SCHEDULER_TICKS_TOTAL.labels(status="ok").inc()
                except Exception as exc:
                    await session.rollback()
                    SCHEDULER_TICKS_TOTAL.labels(status="error").inc()
                    logger.error(
                        "Scheduler error for campaign %s: %s",
                        campaign.id,
                        exc,
                        exc_info=True,
                    )

        return processed

    async def start(self, interval_seconds: float = 5.0) -> None:
        if self._running:
            return
        self._running = True
        WORKER_UP.labels(worker="campaign_scheduler").set(1)
        logger.info("Starting CampaignSchedulerService (interval=%.2fs)", interval_seconds)

        async def _loop() -> None:
            while self._running:
                try:
                    await self.run_tick()
                except asyncio.CancelledError:
                    break
                except Exception as exc:
                    logger.error("CampaignSchedulerService tick error: %s", exc, exc_info=True)
                await asyncio.sleep(interval_seconds)

        self._task = asyncio.create_task(_loop())

    async def stop(self) -> None:
        if not self._running and self._task is None:
            return
        self._running = False
        WORKER_UP.labels(worker="campaign_scheduler").set(0)
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        logger.info("Stopped CampaignSchedulerService")
