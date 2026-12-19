"""Discrete-event simulation engine driving actual SmartDialer production services."""
import asyncio
from datetime import datetime, timezone, timedelta
import logging
import math
import os
import tempfile
from typing import Optional, Dict, Any, List, Set, Tuple
import uuid

from sqlalchemy import select, update, func, and_, or_
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from smartdialer.domain.models.base import Base
from smartdialer.domain.models import Agent, Borrower, Campaign, CallRecord, OutboxEvent
from smartdialer.domain.enums import (
    AgentStatus,
    BorrowerStatus,
    CallStatus,
    DialingMode,
    CampaignStatus,
    OutboxStatus,
    ACTIVE_CALL_STATUSES,
)
from smartdialer.application.allocation.allocator import CallAllocator
from smartdialer.application.allocation.lease import ReservationLeaseService
from smartdialer.application.pacing.engine import PredictivePacingEngine
from smartdialer.application.pacing.models import PacingTelemetry
from smartdialer.application.pacing.ewma import EWMAEstimator
from smartdialer.application.safety.controller import SafetyController
from smartdialer.application.safety.recovery import SafetyRecoveryTracker
from smartdialer.application.events.provider_event_processor import ProviderEventProcessor
from smartdialer.infrastructure.workers.outbox_dispatcher import OutboxDispatcherService
from smartdialer.infrastructure.recovery.recovery_service import RecoveryService
from smartdialer.infrastructure.providers.registry import TelecomProviderRegistry

from smartdialer.simulation.clock import SimulatedClock
from smartdialer.simulation.event_queue import SimulationEventQueue
from smartdialer.simulation.models import SimulationEvent, EventType, EventPriority
from smartdialer.simulation.configuration import SimulationConfig
from smartdialer.simulation.circuit_breaker import SimulatedCircuitBreakerRegistry
from smartdialer.simulation.providers.simulated_provider import SimulatedTelecomProvider
from smartdialer.simulation.metrics import SimulationMetricsCollector, SimulationMetrics

logger = logging.getLogger(__name__)


class DiscreteEventSimulationEngine:
    """
    Deterministic discrete-event simulation engine for SmartDialer.
    
    Invariants:
    1. Exercises ACTUAL production services (CallAllocator, OutboxDispatcherService,
       ProviderEventProcessor, SafetyController, RecoveryService, StateMachines).
    2. Driven entirely by SimulatedClock with zero real time.sleep() or wall-clock waits.
    3. Deterministic event queue ordered strictly by (timestamp, priority, sequence_id).
    4. Evaluates continuous and final safety invariants on every discrete step.
    5. Completely reproducible: identical configuration and seed yield identical results.
    """

    def __init__(self, config: SimulationConfig, db_url: Optional[str] = None):
        self.config = config
        self.seed = config.seed
        self.clock = SimulatedClock()
        self.event_queue = SimulationEventQueue()
        self.metrics = SimulationMetricsCollector(
            scenario_name=config.scenario_name,
            seed=config.seed,
        )

        # Database Setup
        self._temp_dir: Optional[str] = None
        self._db_file: Optional[str] = None
        if db_url is None:
            self._temp_dir = tempfile.mkdtemp()
            self._db_file = os.path.join(self._temp_dir, f"sim_{uuid.uuid4().hex[:8]}.db")
            self.db_url = f"sqlite+aiosqlite:///{self._db_file}"
        else:
            self.db_url = db_url

        self.engine = create_async_engine(
            self.db_url,
            connect_args={"timeout": 60.0} if "sqlite" in self.db_url else {},
            poolclass=NullPool,
        )
        self.session_factory = async_sessionmaker(
            bind=self.engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )

        # Telephony & Provider
        self.provider = SimulatedTelecomProvider(
            name="simulated_carrier",
            clock=self.clock,
            event_queue=self.event_queue,
            seed=self.seed,
            call_setup_latency_seconds=config.call_setup_latency_seconds,
            default_answer_rate=config.answer_rate,
            default_talk_time_seconds=config.avg_talk_time_seconds,
            default_ring_duration_seconds=config.ring_duration_seconds,
            provider_failure_rate=config.provider_failure_rate,
            provider_timeout_rate=config.provider_timeout_rate,
            webhook_duplication_rate=config.webhook_duplication_rate,
            webhook_reorder_rate=config.webhook_reorder_rate,
        )
        self.provider_registry = TelecomProviderRegistry()
        self.provider_registry.register(self.provider)

        # Circuit breaker hooked to simulated clock
        self.circuit_registry = SimulatedCircuitBreakerRegistry(
            clock=self.clock,
            cooldown_seconds=15.0,
        )

        # Production Services
        self.allocator = CallAllocator(
            session_factory=self.session_factory,
            default_lease_seconds=30.0,
            default_heartbeat_window_seconds=45.0,
        )
        self.outbox_dispatcher = OutboxDispatcherService(
            session_factory=self.session_factory,
            provider_registry=self.provider_registry,
            circuit_breaker_registry=self.circuit_registry,
            worker_id="sim_dispatcher_worker",
            lease_duration_seconds=30.0,
        )
        self.event_processor = ProviderEventProcessor(
            session_factory=self.session_factory,
        )
        self.pacing_engine = PredictivePacingEngine(
            safety_margin=config.safety_margin,
            turnover_haircut=config.turnover_haircut,
            default_ring_time_sec=config.ring_duration_seconds,
        )
        self.safety_recovery_tracker = SafetyRecoveryTracker()
        self.safety_controller = SafetyController(
            circuit_breaker_registry=self.circuit_registry,
            recovery_tracker=self.safety_recovery_tracker,
        )
        self.recovery_service = RecoveryService(
            session_factory=self.session_factory,
            provider_registry=self.provider_registry,
            event_processor=self.event_processor,
            worker_id="sim_recovery_worker",
            recovery_lease_seconds=30.0,
        )

        # EWMA Telemetry Estimators
        self.answer_rate_ewma = EWMAEstimator(alpha=0.2, initial_value=config.answer_rate)
        self.talk_time_ewma = EWMAEstimator(alpha=0.2, initial_value=config.avg_talk_time_seconds)

        # Campaign ID reference
        self.campaign_id: int = 1

    async def initialize(self) -> None:
        """Create database tables and seed campaign, agents, and borrowers."""
        # 1. Initialize schema
        async with self.engine.begin() as conn:
            if "sqlite" in self.db_url:
                await conn.exec_driver_sql("PRAGMA journal_mode=WAL;")
                await conn.exec_driver_sql("PRAGMA foreign_keys=ON;")
                await conn.exec_driver_sql("PRAGMA busy_timeout=30000;")
            await conn.run_sync(Base.metadata.create_all)

        start_time = self.clock.now()

        # 2. Seed Campaign
        async with self.session_factory() as session:
            campaign = Campaign(
                name=self.config.scenario_name,
                status=CampaignStatus.ACTIVE.value,
                dialing_mode=self.config.dialing_mode.value,
                max_concurrent_calls=self.config.max_concurrent_calls,
                target_abandonment_rate=self.config.target_abandonment_rate,
                provider_name=self.provider.name,
            )
            session.add(campaign)
            await session.flush()
            self.campaign_id = campaign.id

            # 3. Seed Agents
            for i in range(1, self.config.num_agents + 1):
                agent = Agent(
                    campaign_id=self.campaign_id,
                    name=f"Agent_{i:04d}",
                    status=AgentStatus.AVAILABLE.value,
                    last_heartbeat_at=start_time,
                )
                session.add(agent)
                await session.flush()
                self.metrics.register_agent(agent.id, AgentStatus.AVAILABLE, start_time)

            # 4. Seed Borrowers
            borrowers = [
                Borrower(
                    campaign_id=self.campaign_id,
                    name=f"Borrower_{j:05d}",
                    phone_number=f"+1555{j:07d}",
                    status=BorrowerStatus.PENDING.value,
                )
                for j in range(1, self.config.num_borrowers + 1)
            ]
            session.add_all(borrowers)
            await session.commit()

        # Initialize Safety Controller baseline
        self.safety_controller.set_campaign_baseline(self.campaign_id, self.config.num_agents)

        # 5. Schedule recurring periodic simulation events
        self._schedule_recurring_events(start_time)

        # 6. Schedule Dynamic scenario events if defined
        self._schedule_dynamic_events(start_time)

    def _schedule_recurring_events(self, start_time: datetime) -> None:
        """Schedule initial recurring events."""
        # Pacing cycle (every pacing_interval_seconds)
        self.event_queue.schedule(
            event_type=EventType.PACING_EVALUATION,
            timestamp=start_time,
            priority=EventPriority.LOW,
            description="Initial pacing evaluation",
        )
        # Agent Heartbeats (every heartbeat_interval_seconds)
        self.event_queue.schedule(
            event_type=EventType.AGENT_HEARTBEAT,
            timestamp=start_time + timedelta(seconds=self.config.heartbeat_interval_seconds),
            priority=EventPriority.BACKGROUND,
            description="Recurring agent heartbeat sweep",
        )
        # Recovery sweep (every recovery_interval_seconds)
        self.event_queue.schedule(
            event_type=EventType.RECOVERY_SWEEP,
            timestamp=start_time + timedelta(seconds=self.config.recovery_interval_seconds),
            priority=EventPriority.BACKGROUND,
            description="Recurring recovery sweep",
        )

    def _schedule_dynamic_events(self, start_time: datetime) -> None:
        """Schedule dynamic period transitions for Scenario D."""
        if not self.config.dynamic_periods:
            return

        # Hook dynamic condition resolver into provider
        self.provider.dynamic_condition_resolver = (
            lambda sec: self._resolve_dynamic_conditions(sec)
        )

        for period in self.config.dynamic_periods:
            p_start = start_time + timedelta(seconds=period.start_second)
            p_end = start_time + timedelta(seconds=period.end_second)

            # Schedule profile shift
            self.event_queue.schedule(
                event_type=EventType.WORKLOAD_PROFILE_SHIFT,
                timestamp=p_start,
                payload={
                    "answer_rate": period.answer_rate,
                    "avg_talk_time_seconds": period.avg_talk_time_seconds,
                    "agent_reduction_pct": period.active_agent_reduction_pct,
                },
                priority=EventPriority.NORMAL,
                description=f"Profile shift at t={period.start_second}s (answer={period.answer_rate})",
            )

            # Schedule outage windows if applicable
            if period.is_outage:
                self.event_queue.schedule(
                    event_type=EventType.PROVIDER_OUTAGE_START,
                    timestamp=p_start,
                    priority=EventPriority.CRITICAL,
                    description=f"Carrier outage start at t={period.start_second}s",
                )
                self.event_queue.schedule(
                    event_type=EventType.PROVIDER_OUTAGE_END,
                    timestamp=p_end,
                    priority=EventPriority.CRITICAL,
                    description=f"Carrier outage end at t={period.end_second}s",
                )

            # Schedule latency spikes if applicable
            if period.provider_latency_seconds > self.config.call_setup_latency_seconds:
                self.event_queue.schedule(
                    event_type=EventType.PROVIDER_LATENCY_SPIKE_START,
                    timestamp=p_start,
                    payload={"multiplier": period.provider_latency_seconds / self.config.call_setup_latency_seconds},
                    priority=EventPriority.NORMAL,
                    description=f"Carrier latency spike start at t={period.start_second}s",
                )
                self.event_queue.schedule(
                    event_type=EventType.PROVIDER_LATENCY_SPIKE_END,
                    timestamp=p_end,
                    priority=EventPriority.NORMAL,
                    description=f"Carrier latency spike end at t={period.end_second}s",
                )

    def _resolve_dynamic_conditions(self, elapsed_sec: float) -> Dict[str, Any]:
        """Resolve active dynamic conditions for provider callback."""
        period = self.config.get_period_for_second(elapsed_sec)
        if not period:
            return {}
        return {
            "answer_rate": period.answer_rate,
            "avg_talk_time_seconds": period.avg_talk_time_seconds,
            "provider_latency_seconds": period.provider_latency_seconds,
            "provider_failure_rate": period.provider_failure_rate,
            "provider_timeout_rate": period.provider_timeout_rate,
            "is_outage": period.is_outage,
        }

    async def run(self) -> SimulationMetrics:
        """
        Execute the deterministic simulation loop until duration_seconds is reached
        or the event queue is exhausted.
        """
        max_duration = self.config.duration_seconds
        start_time = self.clock.now()
        end_time = start_time + timedelta(seconds=max_duration)

        while not self.event_queue.is_empty():
            next_event = self.event_queue.peek()
            if next_event and next_event.timestamp > end_time:
                break

            event = self.event_queue.pop()
            # Advance simulated clock to event timestamp
            self.clock.advance_to(event.timestamp)

            # Dispatch discrete event to appropriate handler
            await self._process_event(event)

            # Verify instantaneous invariant: Connected calls <= Total capacity
            await self._verify_instantaneous_invariants()

        # Final clock flush to simulation duration
        if self.clock.now() < end_time:
            self.clock.advance_to(end_time)

        # Run final post-simulation convergence recovery sweeps
        final_now = self.clock.now()
        await self.recovery_service.run_once(now=final_now)

        # Final audit of database state & unresolved calls
        metrics_summary = await self._compile_final_metrics(final_now)
        return metrics_summary

    async def _process_event(self, event: SimulationEvent) -> None:
        """Route event to designated handler."""
        current_time = self.clock.now()

        if event.event_type == EventType.PACING_EVALUATION:
            await self._handle_pacing_evaluation(current_time)

        elif event.event_type == EventType.OUTBOX_DISPATCH:
            await self._handle_outbox_dispatch(current_time)

        elif event.event_type == EventType.WEBHOOK_DELIVERY:
            await self._handle_webhook_delivery(event.payload, current_time)

        elif event.event_type == EventType.AGENT_WRAPUP_COMPLETE:
            await self._handle_agent_wrapup_complete(event.payload, current_time)

        elif event.event_type == EventType.AGENT_HEARTBEAT:
            await self._handle_agent_heartbeat(current_time)

        elif event.event_type == EventType.RECOVERY_SWEEP:
            await self._handle_recovery_sweep(current_time)

        elif event.event_type == EventType.WORKLOAD_PROFILE_SHIFT:
            await self._handle_workload_profile_shift(event.payload, current_time)

        elif event.event_type == EventType.PROVIDER_OUTAGE_START:
            self.provider.set_outage(True)

        elif event.event_type == EventType.PROVIDER_OUTAGE_END:
            self.provider.set_outage(False)

        elif event.event_type == EventType.PROVIDER_LATENCY_SPIKE_START:
            self.provider.set_latency_multiplier(event.payload.get("multiplier", 2.0))

        elif event.event_type == EventType.PROVIDER_LATENCY_SPIKE_END:
            self.provider.set_latency_multiplier(1.0)

    async def _handle_pacing_evaluation(self, now: datetime) -> None:
        """Execute one cycle of dialing evaluation (Progressive or Predictive)."""
        mode = self.config.dialing_mode

        if mode == DialingMode.PROGRESSIVE:
            await self._execute_progressive_cycle(now)
        else:
            await self._execute_predictive_cycle(now)

        # Schedule next pacing evaluation
        next_pacing_time = now + timedelta(seconds=self.config.pacing_interval_seconds)
        self.event_queue.schedule(
            event_type=EventType.PACING_EVALUATION,
            timestamp=next_pacing_time,
            priority=EventPriority.LOW,
            description="Recurring pacing evaluation",
        )

    async def _execute_progressive_cycle(self, now: datetime) -> None:
        """Progressive mode: strictly dials 1 call per eligible available agent."""
        # Query eligible available agents
        heartbeat_cutoff = now - timedelta(seconds=45.0)
        async with self.session_factory() as session:
            stmt = select(Agent.id).where(
                Agent.campaign_id == self.campaign_id,
                Agent.status == AgentStatus.AVAILABLE.value,
                Agent.last_heartbeat_at.is_not(None),
                Agent.last_heartbeat_at >= heartbeat_cutoff,
            )
            res = await session.execute(stmt)
            available_agent_ids = [r[0] for r in res.fetchall()]

        dispatched_count = 0
        for ag_id in available_agent_ids:
            alloc_res = await self.allocator.allocate(
                campaign_id=self.campaign_id,
                agent_id=ag_id,
                now=now,
            )
            if alloc_res.success:
                dispatched_count += 1
                self.metrics.calls_attempted += 1
                self.metrics.verify_instantaneous_allocation(alloc_res.agent_id, alloc_res.call_id, now)
                self.metrics.record_agent_transition(alloc_res.agent_id, AgentStatus.RESERVED, now)

        self.metrics.record_pacing_evaluation(
            proposed=len(available_agent_ids),
            authorized=dispatched_count,
            is_reduced=False,
            is_rejected=(len(available_agent_ids) > 0 and dispatched_count == 0),
            is_fallback=False,
        )

        if dispatched_count > 0:
            self.metrics.verify_dispatch_authorization(dispatched_count, len(available_agent_ids), now)
            self.metrics.record_dispatch(dispatched_count)
            # Schedule outbox dispatch immediately at now
            self.event_queue.schedule(
                event_type=EventType.OUTBOX_DISPATCH,
                timestamp=now,
                priority=EventPriority.NORMAL,
                description=f"Progressive dispatch of {dispatched_count} calls",
            )

    async def _execute_predictive_cycle(self, now: datetime) -> None:
        """Predictive mode: PredictivePacingEngine -> SafetyController -> CallAllocator."""
        # 1. Query Authoritative Campaign State
        async with self.session_factory() as session:
            campaign = await session.get(Campaign, self.campaign_id)
            if not campaign or campaign.status != CampaignStatus.ACTIVE.value:
                return

            auth_state = await self.safety_controller.build_authoritative_state(
                session=session,
                campaign=campaign,
                now=now,
            )

        # 2. Build Telemetry snapshot for PredictivePacingEngine
        telemetry = PacingTelemetry(
            campaign_id=self.campaign_id,
            available_agents=auth_state.available_agents,
            connected_agents=auth_state.connected_agents,
            ringing_calls=auth_state.ringing_calls,
            initiated_calls=auth_state.initiated_calls,
            ewma_answer_rate=self.answer_rate_ewma.value or self.config.answer_rate,
            ewma_talk_time_sec=self.talk_time_ewma.value or self.config.avg_talk_time_seconds,
            ring_time_sec=self.config.ring_duration_seconds,
            circuit_state=auth_state.provider_circuit_state,
            provider_error_rate=auth_state.provider_error_rate,
            sample_count=self.answer_rate_ewma.sample_count,
            timestamp=now,
        )

        # 3. Calculate Pacing Proposal
        proposal = self.pacing_engine.calculate_proposal(telemetry)

        # 4. Safety Controller Authorization (Non-Bypassable Compliance Boundary)
        safety_result = self.safety_controller.evaluate(
            proposal=proposal,
            authoritative_state=auth_state,
            now_monotonic=self.clock.monotonic(),
        )

        approved = safety_result.approved_calls
        is_reduced = approved < proposal.proposed_calls and approved > 0
        is_rejected = proposal.proposed_calls > 0 and approved == 0
        is_fallback = "FALLBACK" in safety_result.reason_code or "CIRCUIT" in safety_result.reason_code

        self.metrics.record_pacing_evaluation(
            proposed=proposal.proposed_calls,
            authorized=approved,
            is_reduced=is_reduced,
            is_rejected=is_rejected,
            is_fallback=is_fallback,
        )

        # 5. Dispatch Authorized Calls
        dispatched_count = 0
        if approved > 0:
            for _ in range(approved):
                alloc_res = await self.allocator.allocate(
                    campaign_id=self.campaign_id,
                    agent_id=None,  # Predictive auto-selection
                    now=now,
                )
                if alloc_res.success:
                    dispatched_count += 1
                    self.metrics.calls_attempted += 1
                    self.metrics.verify_instantaneous_allocation(alloc_res.agent_id, alloc_res.call_id, now)
                    self.metrics.record_agent_transition(alloc_res.agent_id, AgentStatus.RESERVED, now)
                else:
                    # Concurrency or lead exhaustion
                    break

        if dispatched_count > 0:
            self.metrics.verify_dispatch_authorization(dispatched_count, approved, now)
            self.metrics.record_dispatch(dispatched_count)
            # Schedule outbox dispatch immediately at now
            self.event_queue.schedule(
                event_type=EventType.OUTBOX_DISPATCH,
                timestamp=now,
                priority=EventPriority.NORMAL,
                description=f"Predictive dispatch of {dispatched_count} calls",
            )

    async def _handle_outbox_dispatch(self, now: datetime) -> None:
        """Claim and dispatch pending outbox events through OutboxDispatcherService."""
        claimed = await self.outbox_dispatcher.claim_pending_events(batch_size=50, now=now)
        for event in claimed:
            res = await self.outbox_dispatcher.dispatch_claimed_event(event, now=now)
            self.metrics.record_provider_result(res.outcome or res.status, res.latency_ms)
            if res.success:
                self.metrics.calls_submitted += 1
                # Transition agent from RESERVED to DIALING
                agent_id = event.payload.get("agent_id")
                if agent_id:
                    self.metrics.record_agent_transition(agent_id, AgentStatus.DIALING, now)

    async def _handle_webhook_delivery(self, payload: Dict[str, Any], now: datetime) -> None:
        """Process inbound carrier webhook through ProviderEventProcessor."""
        provider_name = payload.get("provider_name", self.provider.name)
        call_id = payload.get("call_id")

        result = await self.event_processor.ingest_and_process(
            provider_name=provider_name,
            payload=payload,
            now=now,
        )

        self.metrics.record_webhook(
            is_duplicate=(not result.applied and "DUPLICATE" in result.outcome),
            is_out_of_order=(result.applied and result.outcome == "COMPLETED_OUT_OF_ORDER"),
        )

        if not result.applied:
            return

        # Fetch affected agent and call records
        async with self.session_factory() as session:
            call = await session.get(CallRecord, call_id)
            agent = await session.get(Agent, call.agent_id) if (call and call.agent_id) else None

        raw_event_type = payload.get("event_type", "").lower()
        new_status = result.new_call_status

        # Task 2: Validate orphan answered call invariant against authoritative DB state
        if raw_event_type == "answered" or new_status == CallStatus.ANSWERED.value:
            self.metrics.verify_orphan_answered_call(
                call_id=call_id,
                call_exists=(call is not None),
                agent_id=call.agent_id if call else None,
                agent_exists=(agent is not None),
                agent_current_call_id=agent.current_call_id if agent else None,
                agent_status=agent.status if agent else None,
                now=now,
            )

        if not call or not agent:
            return

        if raw_event_type == "answered" or new_status == CallStatus.ANSWERED.value:
            self.metrics.calls_answered += 1
            # Update EWMA answer rate
            self.answer_rate_ewma.update(1.0, observation_id=f"ans_{call.id}")
            self.metrics.verify_answered_call_ownership(call.id, agent.id, agent.status, now)
            self.metrics.record_agent_transition(agent.id, AgentStatus(agent.status), now)

        elif raw_event_type == "bridging" or new_status == CallStatus.BRIDGING.value:
            self.metrics.record_agent_transition(agent.id, AgentStatus(agent.status), now)

        elif raw_event_type == "connected" or new_status == CallStatus.CONNECTED.value:
            self.metrics.calls_connected += 1
            self.metrics.record_agent_transition(agent.id, AgentStatus(agent.status), now)

        elif raw_event_type == "completed" or new_status == CallStatus.COMPLETED.value:
            self.metrics.calls_completed += 1
            talk_sec = payload.get("talk_time_seconds")
            if talk_sec and talk_sec > 0:
                self.talk_time_ewma.update(float(talk_sec), observation_id=f"talk_{call.id}")

            self.metrics.record_call_terminal(agent.id, call.id)
            # Wrap up
            wrapup_secs = self.config.wrapup_duration_seconds
            if wrapup_secs > 0:
                self.metrics.record_agent_transition(agent.id, AgentStatus.WRAP_UP, now)
                self.event_queue.schedule(
                    event_type=EventType.AGENT_WRAPUP_COMPLETE,
                    timestamp=now + timedelta(seconds=wrapup_secs),
                    payload={"agent_id": agent.id, "call_id": call.id},
                    priority=EventPriority.NORMAL,
                    description=f"Wrap-up completion for agent {agent.id}",
                )
            else:
                self.metrics.record_agent_transition(agent.id, AgentStatus.AVAILABLE, now)

        elif raw_event_type in ("no_answer", "busy", "failed") or new_status in (CallStatus.FAILED.value, CallStatus.CANCELLED.value):
            self.metrics.calls_failed += 1
            self.answer_rate_ewma.update(0.0, observation_id=f"noans_{call.id}")
            self.metrics.record_call_terminal(agent.id, call.id)
            self.metrics.record_agent_transition(agent.id, AgentStatus(agent.status), now)

    async def _handle_agent_wrapup_complete(self, payload: Dict[str, Any], now: datetime) -> None:
        """Agent finishes WRAP_UP and transitions back to AVAILABLE."""
        agent_id = payload.get("agent_id")
        if not agent_id:
            return

        async with self.session_factory() as session:
            agent = await session.get(Agent, agent_id)
            if agent and agent.status == AgentStatus.WRAP_UP.value:
                agent.status = AgentStatus.AVAILABLE.value
                agent.current_call_id = None
                agent.version += 1
                await session.commit()
                self.metrics.record_agent_transition(agent_id, AgentStatus.AVAILABLE, now)

    async def _handle_agent_heartbeat(self, now: datetime) -> None:
        """Periodic heartbeat sweep updating active agent freshness."""
        async with self.session_factory() as session:
            stmt = (
                update(Agent)
                .where(
                    Agent.campaign_id == self.campaign_id,
                    Agent.status.notin_([AgentStatus.OFFLINE.value, AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value]),
                )
                .values(last_heartbeat_at=now)
            )
            await session.execute(stmt)
            await session.commit()

        # Schedule next heartbeat
        self.event_queue.schedule(
            event_type=EventType.AGENT_HEARTBEAT,
            timestamp=now + timedelta(seconds=self.config.heartbeat_interval_seconds),
            priority=EventPriority.BACKGROUND,
            description="Recurring agent heartbeat sweep",
        )

    async def _handle_recovery_sweep(self, now: datetime) -> None:
        """Periodic recovery sweep executing RecoveryService.run_once."""
        sweep_res = await self.recovery_service.run_once(now=now)
        self.metrics.calls_reconciled += (
            sweep_res.calls_reconciled_terminated + sweep_res.calls_reconciled_active
        )

        # Schedule next recovery sweep
        self.event_queue.schedule(
            event_type=EventType.RECOVERY_SWEEP,
            timestamp=now + timedelta(seconds=self.config.recovery_interval_seconds),
            priority=EventPriority.BACKGROUND,
            description="Recurring recovery sweep",
        )

    async def _handle_workload_profile_shift(self, payload: Dict[str, Any], now: datetime) -> None:
        """Handle Scenario D dynamic profile shift."""
        # 1. Update provider parameters
        new_ans = payload.get("answer_rate")
        new_talk = payload.get("avg_talk_time_seconds")
        if new_ans is not None:
            self.provider.answer_rate = float(new_ans)
        if new_talk is not None:
            self.provider.avg_talk_time_seconds = float(new_talk)

        # 2. Sudden Agent Availability Drop if configured
        reduction_pct = payload.get("agent_reduction_pct", 0.0)
        if reduction_pct > 0:
            async with self.session_factory() as session:
                # Find eligible available agents to drop
                stmt = select(Agent).where(
                    Agent.campaign_id == self.campaign_id,
                    Agent.status == AgentStatus.AVAILABLE.value,
                )
                res = await session.execute(stmt)
                available = res.scalars().all()
                drop_count = int(len(available) * reduction_pct)
                for ag in available[:drop_count]:
                    ag.status = AgentStatus.OFFLINE.value
                    ag.version += 1
                    self.metrics.record_agent_transition(ag.id, AgentStatus.OFFLINE, now)
                await session.commit()

    async def _verify_instantaneous_invariants(self) -> None:
        """Audit active database invariants at the end of every event."""
        now = self.clock.now()
        async with self.session_factory() as session:
            # 1. Unassigned active calls check: agent_id IS NULL triggers orphan violation
            res_unassigned = await session.execute(
                select(CallRecord.id, CallRecord.status).where(
                    CallRecord.campaign_id == self.campaign_id,
                    CallRecord.status.in_(ACTIVE_CALL_STATUSES),
                    CallRecord.agent_id.is_(None),
                )
            )
            for c_id, c_status in res_unassigned.all():
                self.metrics.verify_unassigned_active_call(c_id, c_status, now)

            # 2. Overdial check: Active agent-bound calls in ACTIVE_CALL_STATUSES vs Total Campaign Agent Capacity
            res_active_calls = await session.execute(
                select(func.count(CallRecord.id)).where(
                    CallRecord.campaign_id == self.campaign_id,
                    CallRecord.status.in_(ACTIVE_CALL_STATUSES),
                    CallRecord.agent_id.is_not(None),
                )
            )
            active_calls_count = res_active_calls.scalar_one()

            res_cap = await session.execute(
                select(func.count(Agent.id)).where(
                    Agent.campaign_id == self.campaign_id,
                )
            )
            total_capacity = res_cap.scalar_one()

            self.metrics.verify_no_overdial(active_calls_count, total_capacity, now)

            # 3. Duplicate active calls / Double reservation check:
            # Authoritative check: no agent owns multiple active calls in ACTIVE_CALL_STATUSES simultaneously
            res_active = await session.execute(
                select(CallRecord.agent_id, CallRecord.id).where(
                    CallRecord.campaign_id == self.campaign_id,
                    CallRecord.status.in_(ACTIVE_CALL_STATUSES),
                    CallRecord.agent_id.is_not(None),
                )
            )
            agent_active_map: Dict[int, List[int]] = {}
            for ag_id, c_id in res_active.all():
                agent_active_map.setdefault(ag_id, []).append(c_id)
            for ag_id, c_ids in agent_active_map.items():
                if len(c_ids) > 1:
                    self.metrics.verify_no_duplicate_active_calls(ag_id, c_ids, now)

    async def _compile_final_metrics(self, final_now: datetime) -> SimulationMetrics:
        """Audit final database state, count unresolved calls, and produce SimulationMetrics."""
        async with self.session_factory() as session:
            # Audit unresolved calls using authoritative ACTIVE_CALL_STATUSES
            res_unresolved = await session.execute(
                select(func.count(CallRecord.id)).where(
                    CallRecord.campaign_id == self.campaign_id,
                    CallRecord.status.in_(ACTIVE_CALL_STATUSES),
                )
            )
            unresolved_count = res_unresolved.scalar_one()

            # Audit orphan answered calls: answered without valid agent
            stmt_orphans = select(CallRecord).where(
                CallRecord.campaign_id == self.campaign_id,
                CallRecord.status.in_([CallStatus.ANSWERED.value, CallStatus.CONNECTED.value]),
                or_(CallRecord.agent_id.is_(None), CallRecord.agent_id == 0),
            )
            orphans_res = await session.execute(stmt_orphans)
            orphan_answered = len(orphans_res.scalars().all())

            if orphan_answered > 0:
                self.metrics.record_final_violation(
                    violation_type="ORPHAN_ANSWERED_CALLS",
                    details=f"Found {orphan_answered} answered calls with no valid agent ownership at simulation completion",
                    context={"orphan_count": orphan_answered},
                    timestamp=final_now,
                )

        return self.metrics.build_summary(
            duration_seconds=self.config.duration_seconds,
            simulated_duration_seconds=self.clock.elapsed_seconds(),
            now=final_now,
            unresolved_calls_count=unresolved_count,
            orphan_answered_count=orphan_answered,
        )

    async def close(self) -> None:
        """Clean up database engine and temporary files."""
        await self.engine.dispose()
        if self._db_file and os.path.exists(self._db_file):
            try:
                os.remove(self._db_file)
                for ext in ["-wal", "-shm"]:
                    p = self._db_file + ext
                    if os.path.exists(p):
                        os.remove(p)
                if self._temp_dir and os.path.exists(self._temp_dir):
                    os.rmdir(self._temp_dir)
            except Exception:
                pass
