"""Application service orchestrating bounded LangGraph investigations, persistence, and sweeps."""
import asyncio
import json
import logging
import time
from typing import Any, Dict, Optional
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smartdialer.agentic.checkpointer import AgentCheckpointStore
from smartdialer.agentic.graph import build_investigation_graph
from smartdialer.agentic.langfuse_tracer import LangfuseTracer
from smartdialer.agentic.llm_client import AgentLLMClient
from smartdialer.agentic.tools import ReadOnlyAgentToolbox
from smartdialer.application.supervision.orchestrator import SupervisoryOrchestrator
from smartdialer.application.supervision.telemetry import ReadOnlyTelemetryService
from smartdialer.core.config import Settings, get_settings
from smartdialer.domain.enums import CampaignStatus
from smartdialer.domain.models import AgentInvestigationRecord, ApprovalRequestRecord, Campaign
from smartdialer.infrastructure.notifications import SlackNotifier
from smartdialer.metrics.registry import AGENT_LATENCY_SECONDS, AGENT_RUNS_TOTAL, WORKER_UP
from smartdialer.ml import AnswerProbabilityPredictor, DriftMonitor

logger = logging.getLogger(__name__)


class AgenticInvestigationService:
    """Executes bounded LangGraph investigations and persists reports + HITL escalations."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        telemetry_service: ReadOnlyTelemetryService,
        supervisory_orchestrator: SupervisoryOrchestrator,
        ml_predictor: AnswerProbabilityPredictor,
        drift_monitor: DriftMonitor,
        settings: Optional[Settings] = None,
        llm_client: Optional[AgentLLMClient] = None,
        tracer: Optional[LangfuseTracer] = None,
    ):
        self.session_factory = session_factory
        self.settings = settings or get_settings()
        self.toolbox = ReadOnlyAgentToolbox(
            session_factory=session_factory,
            telemetry_service=telemetry_service,
            supervisory_orchestrator=supervisory_orchestrator,
            ml_predictor=ml_predictor,
            drift_monitor=drift_monitor,
        )
        self.llm_client = llm_client or AgentLLMClient(self.settings)
        self.checkpointer = AgentCheckpointStore(session_factory)
        self.tracer = tracer or LangfuseTracer(self.settings)
        self.slack_notifier = SlackNotifier(self.settings)
        self._locks: Dict[Optional[int], asyncio.Lock] = {}
        self._running: bool = False
        self._task: Optional[asyncio.Task[None]] = None

    @property
    def is_running(self) -> bool:
        return self._running

    def _get_lock(self, campaign_id: Optional[int]) -> asyncio.Lock:
        if campaign_id not in self._locks:
            self._locks[campaign_id] = asyncio.Lock()
        return self._locks[campaign_id]

    async def run_investigation(
        self,
        campaign_id: Optional[int] = None,
        trigger_type: str = "MANUAL",
        correlation_id: Optional[str] = None,
        max_tool_steps: int = 4,
    ) -> AgentInvestigationRecord:
        """Run one bounded LangGraph investigation and persist the result (plus HITL row if escalated)."""
        corr_id = correlation_id or f"inv_{uuid.uuid4().hex[:10]}"
        investigation_id = f"inv_{uuid.uuid4().hex[:12]}"
        thread_id = f"campaign_{campaign_id}" if campaign_id is not None else "system_global"

        async with self._get_lock(campaign_id):
            t0 = time.perf_counter()
            trace_id, trace_obj = self.tracer.start_trace(
                name="smartdialer_investigation",
                correlation_id=corr_id,
                campaign_id=campaign_id,
                metadata={"trigger_type": trigger_type, "investigation_id": investigation_id},
            )
            trace_holder = {"trace": trace_obj}
            compiled = build_investigation_graph(
                toolbox=self.toolbox,
                llm_client=self.llm_client,
                checkpointer=self.checkpointer,
                tracer=self.tracer,
                trace_holder=trace_holder,
            )

            final_state = await compiled.ainvoke(
                {
                    "investigation_id": investigation_id,
                    "thread_id": thread_id,
                    "campaign_id": campaign_id,
                    "trigger_type": trigger_type,
                    "correlation_id": corr_id,
                    "trace_id": trace_id,
                    "max_tool_steps": max_tool_steps,
                }
            )
            self.tracer.flush()

            latency_sec = time.perf_counter() - t0
            latency_ms = round(latency_sec * 1000.0, 2)
            report = final_state.get("report") or {}
            mode = str(final_state.get("mode", "DETERMINISTIC_FALLBACK"))
            model_name = str(final_state.get("model_name", "deterministic-rule-synthesizer"))
            disposition = str(final_state.get("disposition", "AUTO_TRIAGED"))
            risk_level = str(report.get("risk_level", "LOW"))
            ref_ids = report.get("referenced_call_ids") or []

            AGENT_RUNS_TOTAL.labels(mode=mode, disposition=disposition).inc()
            AGENT_LATENCY_SECONDS.observe(latency_sec)

            record = AgentInvestigationRecord(
                investigation_id=investigation_id,
                thread_id=thread_id,
                campaign_id=campaign_id,
                trigger_type=trigger_type,
                mode=mode,
                model_name=model_name,
                langfuse_trace_id=trace_id,
                risk_level=risk_level,
                disposition=disposition,
                summary=str(report.get("summary", ""))[:512],
                root_cause=str(report.get("root_cause", "")),
                recommended_action=str(report.get("recommended_action", ""))[:512],
                referenced_call_ids_json=json.dumps(ref_ids),
                confidence=float(report.get("confidence", 0.85)),
                structured_report_json=json.dumps(report, default=str),
                latency_ms=latency_ms,
                token_usage_json=json.dumps(final_state.get("token_usage") or {}),
            )

            async with self.session_factory() as session:
                session.add(record)
                await session.flush()

                if disposition == "ESCALATED_HITL":
                    approval_id = final_state.get("approval_id") or f"apr_{uuid.uuid4().hex[:12]}"
                    primary_call_id = int(ref_ids[0]) if ref_ids else None
                    session.add(
                        ApprovalRequestRecord(
                            approval_id=approval_id,
                            investigation_id=investigation_id,
                            campaign_id=campaign_id,
                            call_id=primary_call_id,
                            risk_level=risk_level,
                            action_type=str(report.get("action_type", "ACKNOWLEDGE_ALERT")),
                            proposed_payload_json=json.dumps(
                                {
                                    "referenced_call_ids": ref_ids,
                                    "recommended_action": report.get("recommended_action", ""),
                                    "is_executable": False,
                                }
                            ),
                            rationale=str(report.get("root_cause", "")),
                            status="PENDING",
                        )
                    )

                await session.commit()
                await session.refresh(record)

            if disposition == "ESCALATED_HITL":
                await self.slack_notifier.notify_escalation(
                    approval_id=approval_id,
                    investigation_id=investigation_id,
                    campaign_id=campaign_id,
                    risk_level=risk_level,
                    action_type=str(report.get("action_type", "ACKNOWLEDGE_ALERT")),
                    summary=record.summary,
                )

            return record

    async def run_sweep_tick(self) -> int:
        """Run one bounded investigation for each ACTIVE campaign; errors are isolated."""
        count = 0
        async with self.session_factory() as session:
            camp_ids = list(
                (
                    await session.execute(
                        select(Campaign.id).where(Campaign.status == CampaignStatus.ACTIVE.value)
                    )
                )
                .scalars()
                .all()
            )
        for cid in camp_ids:
            try:
                await self.run_investigation(campaign_id=cid, trigger_type="SCHEDULED")
                count += 1
            except Exception as exc:
                logger.error("Agent sweep failed for campaign %s: %s", cid, exc, exc_info=True)
        return count

    async def start(self, interval_seconds: float = 60.0) -> None:
        if self._running:
            return
        self._running = True
        WORKER_UP.labels(worker="agent_sweep").set(1)
        logger.info("Starting AgenticInvestigationService sweep (interval=%.1fs)", interval_seconds)

        async def _loop() -> None:
            while self._running:
                try:
                    await self.run_sweep_tick()
                except asyncio.CancelledError:
                    break
                except Exception as exc:
                    logger.error("Agent sweep loop error: %s", exc, exc_info=True)
                await asyncio.sleep(interval_seconds)

        self._task = asyncio.create_task(_loop())

    async def stop(self) -> None:
        if not self._running and self._task is None:
            return
        self._running = False
        WORKER_UP.labels(worker="agent_sweep").set(0)
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        logger.info("Stopped AgenticInvestigationService sweep")
