"""Continuous campaign scheduler strictly routed through PacingEngine -> SafetyController -> CallAllocator."""
import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import logging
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
    ):
        self.session_factory = session_factory
        self.pacing_engine = pacing_engine
        self.safety_controller = safety_controller
        self.call_allocator = call_allocator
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

                    telemetry = PacingTelemetry(
                        campaign_id=campaign.id,
                        available_agents=state.available_agents,
                        connected_agents=state.connected_agents,
                        ringing_calls=state.ringing_calls,
                        initiated_calls=state.initiated_calls,
                        campaign_max_concurrent=campaign.max_concurrent_calls,
                        target_abandonment_rate=campaign.target_abandonment_rate,
                    )
                    proposal = self.pacing_engine.calculate_proposal(telemetry)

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

                    if safety_decision.is_authorized and safety_decision.approved_calls > 0:
                        results = await self.call_allocator.allocate_batch(
                            campaign_id=campaign.id,
                            count=safety_decision.approved_calls,
                            now=ts,
                        )
                        allocated = sum(1 for r in results if getattr(r, "success", False))
                        if allocated > 0:
                            CALLS_ALLOCATED_TOTAL.labels(campaign_id=str(campaign.id)).inc(allocated)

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
