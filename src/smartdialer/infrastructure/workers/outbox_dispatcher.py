"""Outbox Dispatcher Service for asynchronous, reliable telecom dispatch."""
import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
import json
import logging
from typing import Optional, List, Dict, Any
import uuid

from sqlalchemy import select, update, or_, and_
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smartdialer.domain.enums import (
    AgentStatus,
    BorrowerStatus,
    CallStatus,
    OutboxStatus,
    TERMINAL_CALL_STATUSES,
)
from smartdialer.domain.models import Agent, Borrower, Campaign, CallRecord, OutboxEvent
from smartdialer.infrastructure.providers.base import (
    ITelecomProvider,
    InitiateCallRequest,
    InitiateCallResponse,
    ProviderSubmissionOutcome,
)
from smartdialer.infrastructure.providers.registry import TelecomProviderRegistry
from smartdialer.infrastructure.recovery.circuit_breaker import (
    CircuitBreakerRegistry,
    CircuitState,
)
from smartdialer.metrics.registry import (
    OUTBOX_DISPATCH_LATENCY_SECONDS,
    OUTBOX_DISPATCH_TOTAL,
    WORKER_UP,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ClaimedOutboxEvent:
    """Represents an outbox event claimed with an exclusive dispatch lease and fencing generation."""
    event_id: int
    aggregate_id: str
    event_type: str
    payload: Dict[str, Any]
    retry_count: int
    locked_until: datetime
    locked_by: str
    lease_generation: int


@dataclass(frozen=True)
class DispatchResult:
    """Result of attempting to dispatch an outbox event."""
    event_id: int
    call_id: Optional[int]
    success: bool
    status: str  # e.g. "PUBLISHED", "FAILED", "SUBMISSION_UNKNOWN", "CIRCUIT_OPEN", "RETRY_SCHEDULED"
    provider_name: str
    outcome: Optional[str] = None
    provider_call_id: Optional[str] = None
    error_message: Optional[str] = None
    latency_ms: float = 0.0


class OutboxDispatcherService:
    """
    Asynchronous Outbox Dispatcher Service implementing:
    1. Atomic conditional event claiming (exclusive bounded dispatch lease).
    2. Connection-free provider execution (ZERO open DB transactions during network I/O).
    3. Circuit breaker integration (protecting campaigns from carrier outages).
    4. Stable provider idempotency key reuse across all retries and worker crashes.
    5. Robust reconciliation quarantining for uncertain outcomes without releasing resources.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        provider_registry: TelecomProviderRegistry,
        circuit_breaker_registry: Optional[CircuitBreakerRegistry] = None,
        worker_id: Optional[str] = None,
        lease_duration_seconds: float = 30.0,
        max_retries: int = 3,
        batch_size: int = 10,
        provider_timeout_seconds: float = 5.0,
        caller_id: str = "+18005550199",
    ):
        self.session_factory = session_factory
        self.provider_registry = provider_registry
        self.circuit_breaker_registry = circuit_breaker_registry or CircuitBreakerRegistry()
        self.worker_id = worker_id or f"dispatcher_{uuid.uuid4().hex[:8]}"
        self.lease_duration_seconds = lease_duration_seconds
        self.max_retries = max_retries
        self.batch_size = batch_size
        self.provider_timeout_seconds = provider_timeout_seconds
        self.caller_id = caller_id
        self._running: bool = False
        self._task: Optional[asyncio.Task[None]] = None

    @property
    def is_running(self) -> bool:
        return self._running

    async def claim_pending_events(
        self,
        batch_size: Optional[int] = None,
        now: Optional[datetime] = None,
    ) -> List[ClaimedOutboxEvent]:
        """
        Atomically claim eligible pending or expired-lease outbox events.
        
        CRITICAL: Commits claim transaction and releases DB session BEFORE returning.
        No database connection remains open when this method finishes.
        """
        current_time = now or datetime.now(timezone.utc)
        limit = batch_size or self.batch_size
        lease_expiry = current_time + timedelta(seconds=self.lease_duration_seconds)
        claimed_events: List[ClaimedOutboxEvent] = []

        async with self.session_factory() as session:
            # 1. Identify candidate event IDs
            is_pg = session.bind.dialect.name == "postgresql"
            candidates_query = (
                select(OutboxEvent.id)
                .where(
                    or_(
                        OutboxEvent.status == OutboxStatus.PENDING.value,
                        and_(
                            OutboxEvent.status == OutboxStatus.PROCESSING.value,
                            OutboxEvent.locked_until < current_time,
                        ),
                    ),
                    OutboxEvent.retry_count <= self.max_retries,
                )
                .order_by(OutboxEvent.id.asc())
                .limit(limit)
            )

            if is_pg:
                candidates_query = candidates_query.with_for_update(skip_locked=True)

            candidate_res = await session.execute(candidates_query)
            candidate_ids = [row[0] for row in candidate_res.fetchall()]

            if not candidate_ids:
                return []

            # 2. Atomically claim candidates using conditional CAS update
            for cand_id in candidate_ids:
                claim_stmt = (
                    update(OutboxEvent)
                    .where(
                        OutboxEvent.id == cand_id,
                        or_(
                            OutboxEvent.status == OutboxStatus.PENDING.value,
                            and_(
                                OutboxEvent.status == OutboxStatus.PROCESSING.value,
                                OutboxEvent.locked_until < current_time,
                            ),
                        ),
                    )
                    .values(
                        status=OutboxStatus.PROCESSING.value,
                        locked_until=lease_expiry,
                        locked_by=self.worker_id,
                        lease_generation=OutboxEvent.lease_generation + 1,
                        retry_count=OutboxEvent.retry_count + 1,
                    )
                )
                res = await session.execute(claim_stmt)
                if res.rowcount == 1:
                    event = await session.get(OutboxEvent, cand_id)
                    if event:
                        try:
                            payload_data = json.loads(event.payload)
                        except Exception:
                            payload_data = {}
                        claimed_events.append(
                            ClaimedOutboxEvent(
                                event_id=event.id,
                                aggregate_id=event.aggregate_id,
                                event_type=event.event_type,
                                payload=payload_data,
                                retry_count=event.retry_count,
                                locked_until=lease_expiry,
                                locked_by=self.worker_id,
                                lease_generation=event.lease_generation,
                            )
                        )

            # 3. Commit claim transaction
            await session.commit()
            # Session exits here; connection released back to pool.

        return claimed_events

    async def dispatch_claimed_event(
        self,
        claimed: ClaimedOutboxEvent,
        now: Optional[datetime] = None,
    ) -> DispatchResult:
        """
        Execute carrier dispatch for a claimed outbox event.
        
        CRITICAL ARCHITECTURAL INVARIANT:
        This method executes carrier network I/O with ZERO database connections open.
        """
        current_time = now or datetime.now(timezone.utc)
        payload = claimed.payload
        call_id = payload.get("call_id")
        campaign_id = payload.get("campaign_id")
        borrower_id = payload.get("borrower_id")
        phone_number = payload.get("phone_number", "+15550000000")
        idempotency_key = payload.get("idempotency_key", f"call_{call_id}")
        # 1. Resolve Provider from Registry
        try:
            provider = self.provider_registry.get_for_campaign(
                campaign_id or 0,
                fallback_name=payload.get("provider_name"),
            )
            provider_name = provider.name
        except Exception as exc:
            # Unknown provider: mark outbox event failed and persist failure
            fallback_name = payload.get("provider_name") or "unknown"
            await self._persist_terminal_outbox_failure(claimed.event_id, call_id, str(exc))
            return DispatchResult(
                event_id=claimed.event_id,
                call_id=call_id,
                success=False,
                status="FAILED",
                provider_name=fallback_name,
                error_message=str(exc),
            )

        # 2. Check Circuit Breaker Gate
        circuit = self.circuit_breaker_registry.get(provider_name)
        can_dial = await circuit.can_execute()
        if not can_dial:
            # Circuit is OPEN: Preserve event in PENDING status without calling provider.
            # Do NOT mark call as failed!
            await self._revert_claim_for_circuit_open(claimed)
            return DispatchResult(
                event_id=claimed.event_id,
                call_id=call_id,
                success=False,
                status="CIRCUIT_OPEN",
                provider_name=provider_name,
                error_message=f"Circuit breaker for provider '{provider_name}' is OPEN",
            )

        # 3. Execute Carrier Network Call (NO DB CONNECTION HELD)
        req = InitiateCallRequest(
            call_id=call_id or 0,
            campaign_id=campaign_id or 0,
            borrower_id=borrower_id or 0,
            phone_number=phone_number,
            caller_id=self.caller_id,
            idempotency_key=idempotency_key,
        )

        try:
            response = await asyncio.wait_for(
                provider.initiate_call(req),
                timeout=self.provider_timeout_seconds,
            )
        except asyncio.TimeoutError:
            response = InitiateCallResponse(
                outcome=ProviderSubmissionOutcome.TIMEOUT,
                error_code="DISPATCHER_TIMEOUT",
                error_message=f"Provider '{provider_name}' timed out after {self.provider_timeout_seconds}s",
            )
        except Exception as exc:
            response = InitiateCallResponse(
                outcome=ProviderSubmissionOutcome.UNKNOWN,
                error_code="TRANSPORT_ERROR",
                error_message=f"Transport exception during carrier call: {exc}",
            )

        # 4. Feed Result into Circuit Breaker
        await circuit.record_result(
            success=response.is_accepted,
            is_infrastructure_failure=response.is_infrastructure_failure,
        )

        # 5. Open a NEW Short DB Transaction to Persist Result
        result = await self._persist_dispatch_outcome(claimed, response, provider, current_time)
        return result

    async def _persist_dispatch_outcome(
        self,
        claimed: ClaimedOutboxEvent,
        response: InitiateCallResponse,
        provider: ITelecomProvider,
        now: datetime,
    ) -> DispatchResult:
        """Persist provider response in a fresh, short database transaction with lease fencing protection."""
        call_id = claimed.payload.get("call_id")
        provider_name = claimed.payload.get("provider_name") or provider.name
        supports_idempotency = getattr(provider, "supports_idempotency", True)

        async with self.session_factory() as session:
            # 1. Determine target outbox status
            if response.outcome == ProviderSubmissionOutcome.ACCEPTED:
                target_outbox_status = OutboxStatus.PUBLISHED.value
                status_label = "PUBLISHED"
            elif response.outcome == ProviderSubmissionOutcome.REJECTED:
                target_outbox_status = OutboxStatus.FAILED.value
                status_label = "FAILED"
            else:
                # UNKNOWN or TIMEOUT
                if claimed.retry_count >= self.max_retries or not supports_idempotency:
                    target_outbox_status = OutboxStatus.FAILED.value
                    status_label = "FAILED"
                else:
                    target_outbox_status = OutboxStatus.PENDING.value
                    status_label = "SUBMISSION_UNKNOWN"

            # 2. ATOMIC LEASE FENCING CHECK:
            # Verify this worker still exclusively owns the active lease generation.
            # If another worker claimed the event after our lease expired,
            # lease_generation will not match and this update returns rowcount == 0!
            fence_stmt = (
                update(OutboxEvent)
                .where(
                    OutboxEvent.id == claimed.event_id,
                    OutboxEvent.lease_generation == claimed.lease_generation,
                    OutboxEvent.locked_by == claimed.locked_by,
                )
                .values(
                    status=target_outbox_status,
                    processed_at=(now if target_outbox_status in {OutboxStatus.PUBLISHED.value, OutboxStatus.FAILED.value} else None),
                    locked_until=None,
                    locked_by=None,
                )
            )
            fence_res = await session.execute(fence_stmt)
            if fence_res.rowcount == 0:
                # FENCE REJECTION: Stale worker attempting to persist! Abort to protect newer owner
                await session.rollback()
                return DispatchResult(
                    event_id=claimed.event_id,
                    call_id=call_id,
                    success=False,
                    status="FENCED_STALE_DISPATCH_LEASE",
                    provider_name=provider_name,
                    error_message=f"Worker '{self.worker_id}' lease generation {claimed.lease_generation} is stale; persistence aborted to protect newer lease holder",
                )

            # 3. Update CallRecord, Agent, and Borrower entities
            call = await session.get(CallRecord, call_id) if call_id else None
            agent = await session.get(Agent, claimed.payload.get("agent_id")) if claimed.payload.get("agent_id") else None
            borrower = await session.get(Borrower, claimed.payload.get("borrower_id")) if claimed.payload.get("borrower_id") else None
            campaign = await session.get(Campaign, claimed.payload.get("campaign_id")) if claimed.payload.get("campaign_id") else None

            if response.outcome == ProviderSubmissionOutcome.ACCEPTED:
                # --- OUTCOME 1: ACCEPTED ---
                if call:
                    call.status = CallStatus.INITIATED.value
                    call.provider_call_id = response.provider_call_id
                    call.provider_name = provider_name
                    call.dispatched_at = now
                    call.initiated_at = now
                    call.version = (call.version or 1) + 1

                if agent and agent.status == AgentStatus.RESERVED.value:
                    agent.status = AgentStatus.DIALING.value
                    agent.version = (agent.version or 1) + 1

                if borrower and borrower.status == BorrowerStatus.RESERVED.value:
                    borrower.status = BorrowerStatus.DIALING.value
                    borrower.attempt_count = (borrower.attempt_count or 0) + 1
                    borrower.last_attempt_at = now
                    borrower.version = (borrower.version or 1) + 1

                await session.commit()
                return DispatchResult(
                    event_id=claimed.event_id,
                    call_id=call_id,
                    success=True,
                    status="PUBLISHED",
                    provider_name=provider_name,
                    outcome=response.outcome.value,
                    provider_call_id=response.provider_call_id,
                    latency_ms=response.latency_ms,
                )

            elif response.outcome == ProviderSubmissionOutcome.REJECTED:
                # --- OUTCOME 2: DEFINITIVELY REJECTED ---
                if call:
                    call.status = CallStatus.FAILED.value
                    call.failure_reason = response.error_message or response.error_code or "CARRIER_REJECTED"
                    call.completed_at = now
                    call.version = (call.version or 1) + 1

                # Safe release of agent because remote call never placed
                if agent and agent.status == AgentStatus.RESERVED.value:
                    agent.status = AgentStatus.AVAILABLE.value
                    agent.current_call_id = None
                    agent.reserved_until = None
                    agent.version = (agent.version or 1) + 1

                # Handle borrower retry or failure
                if borrower:
                    borrower.attempt_count = (borrower.attempt_count or 0) + 1
                    borrower.last_attempt_at = now
                    max_attempts = campaign.max_attempts_per_borrower if campaign else 3
                    if borrower.attempt_count >= max_attempts:
                        borrower.status = BorrowerStatus.FAILED.value
                    else:
                        borrower.status = BorrowerStatus.PENDING.value
                        cooldown_secs = campaign.cooldown_period_seconds if campaign else 3600
                        borrower.cooldown_until = now + timedelta(seconds=cooldown_secs)
                    borrower.reserved_until = None
                    borrower.version = (borrower.version or 1) + 1

                await session.commit()
                return DispatchResult(
                    event_id=claimed.event_id,
                    call_id=call_id,
                    success=False,
                    status="FAILED",
                    provider_name=provider_name,
                    outcome=response.outcome.value,
                    error_message=response.error_message,
                    latency_ms=response.latency_ms,
                )

            else:
                # --- OUTCOME 3: UNKNOWN or TIMEOUT ---
                # INVARIANT: Quarantines are strictly preserved. Resources must NOT be released!
                if call:
                    call.status = CallStatus.SUBMISSION_UNKNOWN.value
                    call.dispatched_at = now  # Anchors 60-second quench window
                    call.failure_reason = response.error_message or "CARRIER_SUBMISSION_TIMEOUT"
                    call.version = (call.version or 1) + 1

                if agent:
                    agent.status = AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value
                    agent.version = (agent.version or 1) + 1

                if borrower:
                    borrower.status = BorrowerStatus.UNDER_RECONCILIATION.value
                    borrower.version = (borrower.version or 1) + 1

                await session.commit()
                return DispatchResult(
                    event_id=claimed.event_id,
                    call_id=call_id,
                    success=False,
                    status=status_label,
                    provider_name=provider_name,
                    outcome=response.outcome.value,
                    error_message=response.error_message,
                    latency_ms=response.latency_ms,
                )

    async def _revert_claim_for_circuit_open(self, claimed: ClaimedOutboxEvent) -> None:
        """Revert claimed outbox event back to PENDING when circuit breaker is OPEN, with fencing check."""
        async with self.session_factory() as session:
            await session.execute(
                update(OutboxEvent)
                .where(
                    OutboxEvent.id == claimed.event_id,
                    OutboxEvent.lease_generation == claimed.lease_generation,
                    OutboxEvent.locked_by == claimed.locked_by,
                )
                .values(
                    status=OutboxStatus.PENDING.value,
                    locked_until=None,
                    locked_by=None,
                )
            )
            await session.commit()

    async def _persist_terminal_outbox_failure(
        self,
        event_id: int,
        call_id: Optional[int],
        error_msg: str,
    ) -> None:
        """Persist terminal failure for unrecoverable errors (e.g. unknown provider)."""
        async with self.session_factory() as session:
            await session.execute(
                update(OutboxEvent)
                .where(OutboxEvent.id == event_id)
                .values(
                    status=OutboxStatus.FAILED.value,
                    locked_until=None,
                    locked_by=None,
                )
            )
            if call_id:
                await session.execute(
                    update(CallRecord)
                    .where(CallRecord.id == call_id)
                    .values(
                        status=CallStatus.FAILED.value,
                        failure_reason=error_msg,
                    )
                )
            await session.commit()

    async def process_batch(self, batch_size: Optional[int] = None) -> List[DispatchResult]:
        """
        Orchestrate a single dispatch cycle:
        1. Claim pending events atomically in a short DB transaction.
        2. Dispatch each claimed event asynchronously (NO open DB connection).
        3. Persist results in short individual DB transactions.
        """
        claimed_events = await self.claim_pending_events(batch_size=batch_size)
        if not claimed_events:
            return []

        results: List[DispatchResult] = []
        for event in claimed_events:
            res = await self.dispatch_claimed_event(event)
            OUTBOX_DISPATCH_TOTAL.labels(status=res.status, provider=res.provider_name).inc()
            if res.latency_ms > 0:
                OUTBOX_DISPATCH_LATENCY_SECONDS.labels(provider=res.provider_name).observe(
                    res.latency_ms / 1000.0
                )
            results.append(res)
        return results

    async def start(
        self,
        interval_seconds: float = 1.0,
        batch_size: Optional[int] = None,
    ) -> None:
        """Start continuous background outbox dispatch loop."""
        if self._running:
            return
        self._running = True
        WORKER_UP.labels(worker="outbox_dispatcher").set(1)
        logger.info(
            "Starting OutboxDispatcherService '%s' (interval=%.2fs, batch_size=%s)",
            self.worker_id,
            interval_seconds,
            batch_size or self.batch_size,
        )

        async def _loop() -> None:
            backoff = 0.0
            while self._running:
                try:
                    results = await self.process_batch(batch_size=batch_size)
                    backoff = 0.0
                    if results:
                        # Drain quickly when backlog exists
                        await asyncio.sleep(min(0.05, interval_seconds))
                        continue
                except asyncio.CancelledError:
                    break
                except Exception as exc:
                    backoff = min(10.0, (backoff * 2.0) if backoff > 0 else 0.5)
                    logger.error(
                        "OutboxDispatcherService '%s' loop error (backing off %.1fs): %s",
                        self.worker_id,
                        backoff,
                        exc,
                        exc_info=True,
                    )
                    await asyncio.sleep(backoff)
                    continue
                await asyncio.sleep(interval_seconds)

        self._task = asyncio.create_task(_loop())

    async def stop(self) -> None:
        """Gracefully stop background outbox dispatch loop."""
        if not self._running and self._task is None:
            return
        self._running = False
        WORKER_UP.labels(worker="outbox_dispatcher").set(0)
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        logger.info("Stopped OutboxDispatcherService '%s'", self.worker_id)
