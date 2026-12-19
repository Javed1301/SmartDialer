"""Recovery Service for crash recovery, lease reclamation, carrier-assisted reconciliation, and fencing."""
import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
import logging
from typing import Optional, List, Dict, Any, Set
import uuid

from sqlalchemy import select, update, or_, and_
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smartdialer.domain.enums import (
    AgentStatus,
    BorrowerStatus,
    CallStatus,
    CancellationOutcome,
    TERMINAL_CALL_STATUSES,
)
from smartdialer.domain.models import Agent, Borrower, Campaign, CallRecord
from smartdialer.domain.state_machines.call_fsm import CallStateMachine
from smartdialer.application.allocation.lease import ReservationLeaseService
from smartdialer.application.events.provider_event_processor import ProviderEventProcessor
from smartdialer.infrastructure.providers.base import (
    ITelecomProvider,
    CallStatusRequest,
    CallStatusResponse,
    ProviderCallStatus,
    CancelCallRequest,
    CancelCallResponse,
)
from smartdialer.infrastructure.providers.registry import TelecomProviderRegistry

logger = logging.getLogger(__name__)


UNCERTAIN_RECONCILABLE_STATUSES = {
    CallStatus.SUBMISSION_UNKNOWN.value,
    CallStatus.CANCEL_REQUESTED.value,
    CallStatus.RECONCILIATION_REQUIRED.value,
}

POST_DISPATCH_AND_UNCERTAIN_STATUSES = {
    CallStatus.INITIATED.value,
    CallStatus.RINGING.value,
    CallStatus.ANSWERED.value,
    CallStatus.BRIDGING.value,
    CallStatus.CONNECTED.value,
    CallStatus.SUBMISSION_UNKNOWN.value,
    CallStatus.CANCEL_REQUESTED.value,
    CallStatus.RECONCILIATION_REQUIRED.value,
    CallStatus.RECONCILIATION_ESCALATED.value,
}


@dataclass
class RecoverySweepResult:
    """Summary metrics of a recovery service execution cycle."""
    timestamp: datetime
    pre_dispatch_reclaimed_calls: int = 0
    pre_dispatch_reclaimed_agents: int = 0
    pre_dispatch_reclaimed_borrowers: int = 0
    bridge_leases_swept: int = 0
    calls_reconciled_terminated: int = 0
    calls_reconciled_active: int = 0
    calls_escalated: int = 0
    stale_fencing_discards: int = 0
    orphans_cleaned: int = 0
    pending_events_processed: int = 0
    errors: List[str] = field(default_factory=list)


class RecoveryService:
    """
    Distributed Recovery Service ensuring system convergence and safety invariants.

    Core Invariants:
    1. Pre-dispatch reservations (status=RESERVED, dispatched_at IS NULL) are safely reclaimed
       only when provider submission has NOT occurred.
    2. Post-dispatch and uncertain states (INITIATED, RINGING, ANSWERED, BRIDGING, CONNECTED,
       SUBMISSION_UNKNOWN, CANCEL_REQUESTED, RECONCILIATION_*) MUST NEVER release agent or
       borrower merely because a lease expired.
    3. Fencing tokens (recovery_generation, recovery_claimed_by) prevent stale recovery workers
       from overwriting newer state.
    4. Database connections are NEVER held while waiting on carrier network operations.
    5. Inconclusive or timed-out carrier lookups escalate calls to RECONCILIATION_ESCALATED,
       preserving quarantine on agents (AGENT_OCCUPANCY_UNKNOWN) and borrowers (UNDER_RECONCILIATION).
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        provider_registry: TelecomProviderRegistry,
        lease_service: Optional[ReservationLeaseService] = None,
        event_processor: Optional[ProviderEventProcessor] = None,
        worker_id: Optional[str] = None,
        recovery_lease_seconds: float = 30.0,
        bridge_lease_timeout_seconds: float = 15.0,
        batch_size: int = 20,
    ):
        self.session_factory = session_factory
        self.provider_registry = provider_registry
        self.lease_service = lease_service or ReservationLeaseService(session_factory)
        self.event_processor = event_processor or ProviderEventProcessor(session_factory)
        self.worker_id = worker_id or f"recovery_{uuid.uuid4().hex[:8]}"
        self.recovery_lease_seconds = recovery_lease_seconds
        self.bridge_lease_timeout_seconds = bridge_lease_timeout_seconds
        self.batch_size = batch_size

        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._total_sweeps = 0
        self._last_result: Optional[RecoverySweepResult] = None

    @property
    def is_running(self) -> bool:
        return self._running

    def get_metrics(self) -> Dict[str, Any]:
        """Return health and operational metrics for the recovery daemon."""
        return {
            "worker_id": self.worker_id,
            "running": self._running,
            "total_sweeps": self._total_sweeps,
            "recovery_lease_seconds": self.recovery_lease_seconds,
            "last_sweep": {
                "timestamp": self._last_result.timestamp.isoformat() if self._last_result else None,
                "pre_dispatch_reclaimed": self._last_result.pre_dispatch_reclaimed_calls if self._last_result else 0,
                "reconciled_terminated": self._last_result.calls_reconciled_terminated if self._last_result else 0,
                "reconciled_active": self._last_result.calls_reconciled_active if self._last_result else 0,
                "escalated": self._last_result.calls_escalated if self._last_result else 0,
            } if self._last_result else None,
        }

    async def run_once(self, now: Optional[datetime] = None) -> RecoverySweepResult:
        """
        Execute a single full recovery cycle across all sub-components.
        Safe for deterministic unit tests and manual execution.
        """
        current_time = now or datetime.now(timezone.utc)
        result = RecoverySweepResult(timestamp=current_time)

        try:
            # 1. Sweep expired pre-dispatch reservations
            await self._sweep_pre_dispatch_reservations(result, current_time)

            # 2. Sweep expired bridge leases
            await self._sweep_expired_bridge_leases(result, current_time)

            # 3. Reconcile uncertain calls (SUBMISSION_UNKNOWN, CANCEL_REQUESTED, RECONCILIATION_REQUIRED)
            await self._reconcile_uncertain_calls(result, current_time)

            # 4. Sweep orphaned agent and borrower occupancy
            await self._sweep_orphaned_occupancy(result, current_time)

            # 5. Sweep and process pending provider webhook events left by crashes
            if self.event_processor:
                pending_res = await self.event_processor.process_all_pending_events(
                    worker_id=self.worker_id,
                    lease_seconds=self.recovery_lease_seconds,
                    batch_size=self.batch_size,
                    now=current_time,
                )
                result.pending_events_processed = len(pending_res)

        except Exception as exc:
            logger.error("Error during recovery cycle: %s", exc, exc_info=True)
            result.errors.append(str(exc))

        self._total_sweeps += 1
        self._last_result = result
        return result

    async def _sweep_pre_dispatch_reservations(
        self,
        result: RecoverySweepResult,
        current_time: datetime,
    ) -> None:
        """
        Sweep expired pre-dispatch reservations.
        Strict Safety Invariant: Dispatched calls are NEVER reclaimed by this sweep.
        """
        lease_res = await self.lease_service.reclaim_expired_leases(
            now=current_time,
            chunk_size=self.batch_size,
        )
        result.pre_dispatch_reclaimed_calls = lease_res.reclaimed_calls_count
        result.pre_dispatch_reclaimed_agents = lease_res.reclaimed_agents_count
        result.pre_dispatch_reclaimed_borrowers = lease_res.reclaimed_borrowers_count

    async def _sweep_expired_bridge_leases(
        self,
        result: RecoverySweepResult,
        current_time: datetime,
    ) -> None:
        """
        Sweep expired bridge leases.
        Invariant: If bridge lease expires during BRIDGING, NEVER release agent to AVAILABLE.
        Transition call to RECONCILIATION_REQUIRED and quarantine agent to AGENT_OCCUPANCY_UNKNOWN.
        """
        async with self.session_factory() as session:
            stmt = (
                select(CallRecord.id, CallRecord.agent_id, CallRecord.borrower_id)
                .where(
                    CallRecord.status == CallStatus.BRIDGING.value,
                    CallRecord.bridge_lease_expires_at.is_not(None),
                    CallRecord.bridge_lease_expires_at <= current_time,
                )
                .limit(self.batch_size)
            )
            expired_bridges = (await session.execute(stmt)).all()

        for call_id, agent_id, borrower_id in expired_bridges:
            async with self.session_factory() as session:
                try:
                    # Transition call to RECONCILIATION_REQUIRED
                    c_up = await session.execute(
                        update(CallRecord)
                        .where(
                            CallRecord.id == call_id,
                            CallRecord.status == CallStatus.BRIDGING.value,
                            CallRecord.bridge_lease_expires_at <= current_time,
                        )
                        .values(
                            status=CallStatus.RECONCILIATION_REQUIRED.value,
                            failure_reason="BRIDGE_LEASE_EXPIRED",
                            version=CallRecord.version + 1,
                        )
                    )
                    if c_up.rowcount == 0:
                        await session.rollback()
                        continue

                    # Quarantine Agent to AGENT_OCCUPANCY_UNKNOWN
                    if agent_id:
                        await session.execute(
                            update(Agent)
                            .where(Agent.id == agent_id)
                            .values(
                                status=AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value,
                                bridge_lease_expires_at=None,
                                version=Agent.version + 1,
                            )
                        )

                    # Quarantine Borrower to UNDER_RECONCILIATION
                    if borrower_id:
                        await session.execute(
                            update(Borrower)
                            .where(Borrower.id == borrower_id)
                            .values(
                                status=BorrowerStatus.UNDER_RECONCILIATION.value,
                                reserved_until=None,
                                version=Borrower.version + 1,
                            )
                        )

                    await session.commit()
                    result.bridge_leases_swept += 1
                except Exception as exc:
                    await session.rollback()
                    logger.error("Failed to sweep bridge lease for call %s: %s", call_id, exc)

    async def _reconcile_uncertain_calls(
        self,
        result: RecoverySweepResult,
        current_time: datetime,
    ) -> None:
        """
        Reconcile uncertain calls using carrier status lookup and fencing tokens.
        Never holds DB connections during carrier network queries.
        """
        candidates: List[Dict[str, Any]] = []

        # 1. Short DB transaction: atomically claim candidates with lease fencing
        lease_expiry = current_time + timedelta(seconds=self.recovery_lease_seconds)

        async with self.session_factory() as session:
            # Query candidate calls eligible for recovery
            stmt = (
                select(
                    CallRecord.id,
                    CallRecord.provider_name,
                    CallRecord.provider_call_id,
                    CallRecord.idempotency_key,
                    CallRecord.status,
                    CallRecord.recovery_generation,
                )
                .where(
                    CallRecord.status.in_(UNCERTAIN_RECONCILABLE_STATUSES),
                    or_(
                        CallRecord.recovery_lease_expires_at.is_(None),
                        CallRecord.recovery_lease_expires_at <= current_time,
                    ),
                )
                .limit(self.batch_size)
            )
            raw_candidates = (await session.execute(stmt)).all()

            for c_id, p_name, p_call_id, idemp_key, c_status, curr_gen in raw_candidates:
                new_gen = curr_gen + 1
                claim_res = await session.execute(
                    update(CallRecord)
                    .where(
                        CallRecord.id == c_id,
                        CallRecord.status == c_status,
                        or_(
                            CallRecord.recovery_lease_expires_at.is_(None),
                            CallRecord.recovery_lease_expires_at <= current_time,
                        ),
                    )
                    .values(
                        recovery_claimed_by=self.worker_id,
                        recovery_lease_expires_at=lease_expiry,
                        recovery_generation=new_gen,
                    )
                )
                if claim_res.rowcount > 0:
                    candidates.append({
                        "call_id": c_id,
                        "provider_name": p_name,
                        "provider_call_id": p_call_id,
                        "idempotency_key": idemp_key,
                        "status": c_status,
                        "claimed_generation": new_gen,
                    })

            await session.commit()

        # Database session is CLOSED during provider network queries!
        # 2. Query provider without holding any DB connection
        for item in candidates:
            call_id = item["call_id"]
            p_name = item["provider_name"]
            p_call_id = item["provider_call_id"]
            idemp_key = item["idempotency_key"]
            claimed_gen = item["claimed_generation"]

            try:
                provider = self.provider_registry.get(p_name)
            except Exception as exc:
                logger.warning("Provider '%s' unavailable for call %s: %s", p_name, call_id, exc)
                # Escalate because provider cannot be resolved
                await self._apply_reconciliation_escalation(
                    call_id=call_id,
                    claimed_gen=claimed_gen,
                    reason=f"Provider '{p_name}' not found",
                    result=result,
                    current_time=current_time,
                )
                continue

            # Query provider status
            try:
                status_req = CallStatusRequest(
                    provider_call_id=p_call_id,
                    idempotency_key=idemp_key,
                    call_id=call_id,
                )
                carrier_resp: CallStatusResponse = await provider.get_call_status(status_req)
            except Exception as exc:
                logger.warning("Carrier status lookup failed for call %s: %s", call_id, exc)
                carrier_resp = CallStatusResponse(
                    status=ProviderCallStatus.TIMEOUT,
                    details=str(exc),
                )

            # 3. Short DB transaction: Apply reconciliation result guarded by fencing token
            await self._apply_carrier_lookup_result(
                call_id=call_id,
                claimed_gen=claimed_gen,
                carrier_resp=carrier_resp,
                result=result,
                current_time=current_time,
            )

    async def _apply_carrier_lookup_result(
        self,
        call_id: int,
        claimed_gen: int,
        carrier_resp: CallStatusResponse,
        result: RecoverySweepResult,
        current_time: datetime,
    ) -> None:
        """
        Apply carrier status query result guarded strictly by fencing token.
        If another recovery worker claimed this call in the meantime, rowcount is 0
        and result is safely discarded.
        """
        c_status = carrier_resp.status

        async with self.session_factory() as session:
            # Check authoritative call state and verify fencing token
            call = (
                await session.execute(
                    select(CallRecord).where(
                        CallRecord.id == call_id,
                        CallRecord.recovery_generation == claimed_gen,
                        CallRecord.recovery_claimed_by == self.worker_id,
                    )
                )
            ).scalar_one_or_none()

            if not call:
                # Fencing token mismatch: stale worker result discarded safely
                result.stale_fencing_discards += 1
                logger.info(
                    "Stale recovery worker %s discarded result for call %s (gen %s expired)",
                    self.worker_id,
                    call_id,
                    claimed_gen,
                )
                return

            # Branch based on carrier authoritative status
            if c_status in {ProviderCallStatus.TERMINATED, ProviderCallStatus.CONFIRMED_ABSENCE}:
                # Authoritative carrier termination confirmed
                target_terminal = CallStatus.CANCELLED if call.status == CallStatus.CANCEL_REQUESTED.value else CallStatus.FAILED
                
                # Atomic conditional mutation guarded strictly by fencing generation and ownership
                upd_res = await session.execute(
                    update(CallRecord)
                    .where(
                        CallRecord.id == call_id,
                        CallRecord.recovery_generation == claimed_gen,
                        CallRecord.recovery_claimed_by == self.worker_id,
                    )
                    .values(
                        status=target_terminal.value,
                        completed_at=current_time,
                        failure_reason=f"CARRIER_RECONCILED_{c_status.value}",
                        recovery_claimed_by=None,
                        recovery_lease_expires_at=None,
                        version=CallRecord.version + 1,
                    )
                )
                if upd_res.rowcount == 0:
                    result.stale_fencing_discards += 1
                    await session.rollback()
                    return

                # Safely release Agent to AVAILABLE ONLY if still assigned to this call
                if call.agent_id:
                    await session.execute(
                        update(Agent)
                        .where(
                            Agent.id == call.agent_id,
                            or_(
                                Agent.current_call_id == call.id,
                                Agent.current_call_id.is_(None),
                            ),
                        )
                        .values(
                            status=AgentStatus.AVAILABLE.value,
                            current_call_id=None,
                            reserved_until=None,
                            bridge_lease_expires_at=None,
                            version=Agent.version + 1,
                        )
                    )

                # Safely release Borrower
                if call.borrower_id:
                    await session.execute(
                        update(Borrower)
                        .where(Borrower.id == call.borrower_id)
                        .values(
                            status=BorrowerStatus.PENDING.value,
                            reserved_until=None,
                            version=Borrower.version + 1,
                        )
                    )

                await session.commit()
                result.calls_reconciled_terminated += 1

            elif c_status in {ProviderCallStatus.RINGING, ProviderCallStatus.ANSWERED, ProviderCallStatus.ACTIVE, ProviderCallStatus.INITIATED}:
                # Call is active on carrier!
                # Update call to active status; agent and borrower remain occupied!
                new_status = CallStatus.RINGING.value if c_status == ProviderCallStatus.RINGING else CallStatus.ANSWERED.value
                if not CallStateMachine.can_transition(CallStatus(call.status), CallStatus(new_status)):
                    new_status = call.status

                upd_res = await session.execute(
                    update(CallRecord)
                    .where(
                        CallRecord.id == call_id,
                        CallRecord.recovery_generation == claimed_gen,
                        CallRecord.recovery_claimed_by == self.worker_id,
                    )
                    .values(
                        status=new_status,
                        recovery_claimed_by=None,
                        recovery_lease_expires_at=None,
                        version=CallRecord.version + 1,
                    )
                )
                if upd_res.rowcount == 0:
                    result.stale_fencing_discards += 1
                    await session.rollback()
                    return

                await session.commit()
                result.calls_reconciled_active += 1

            elif c_status in {ProviderCallStatus.TIMEOUT, ProviderCallStatus.UNKNOWN, ProviderCallStatus.NOT_FOUND}:
                # Ambiguous or inconclusive carrier response
                # CRITICAL INVARIANT: DO NOT release resources. Escalate to RECONCILIATION_ESCALATED.
                upd_res = await session.execute(
                    update(CallRecord)
                    .where(
                        CallRecord.id == call_id,
                        CallRecord.recovery_generation == claimed_gen,
                        CallRecord.recovery_claimed_by == self.worker_id,
                    )
                    .values(
                        status=CallStatus.RECONCILIATION_ESCALATED.value,
                        failure_reason=f"CARRIER_LOOKUP_INCONCLUSIVE_{c_status.value}: {carrier_resp.details or ''}",
                        recovery_claimed_by=None,
                        recovery_lease_expires_at=None,
                        version=CallRecord.version + 1,
                    )
                )
                if upd_res.rowcount == 0:
                    result.stale_fencing_discards += 1
                    await session.rollback()
                    return

                # Agent remains quarantined in AGENT_OCCUPANCY_UNKNOWN
                if call.agent_id:
                    await session.execute(
                        update(Agent)
                        .where(
                            Agent.id == call.agent_id,
                            or_(
                                Agent.current_call_id == call.id,
                                Agent.current_call_id.is_(None),
                            ),
                        )
                        .values(
                            status=AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value,
                            version=Agent.version + 1,
                        )
                    )

                # Borrower remains quarantined in UNDER_RECONCILIATION
                if call.borrower_id:
                    await session.execute(
                        update(Borrower)
                        .where(Borrower.id == call.borrower_id)
                        .values(
                            status=BorrowerStatus.UNDER_RECONCILIATION.value,
                            reserved_until=None,
                            version=Borrower.version + 1,
                        )
                    )

                await session.commit()
                result.calls_escalated += 1

    async def _apply_reconciliation_escalation(
        self,
        call_id: int,
        claimed_gen: int,
        reason: str,
        result: RecoverySweepResult,
        current_time: datetime,
    ) -> None:
        """Escalate call to RECONCILIATION_ESCALATED when provider lookup is impossible."""
        async with self.session_factory() as session:
            call = (
                await session.execute(
                    select(CallRecord).where(
                        CallRecord.id == call_id,
                        CallRecord.recovery_generation == claimed_gen,
                        CallRecord.recovery_claimed_by == self.worker_id,
                    )
                )
            ).scalar_one_or_none()

            if not call:
                result.stale_fencing_discards += 1
                return

            upd_res = await session.execute(
                update(CallRecord)
                .where(
                    CallRecord.id == call_id,
                    CallRecord.recovery_generation == claimed_gen,
                    CallRecord.recovery_claimed_by == self.worker_id,
                )
                .values(
                    status=CallStatus.RECONCILIATION_ESCALATED.value,
                    failure_reason=reason,
                    recovery_claimed_by=None,
                    recovery_lease_expires_at=None,
                    version=CallRecord.version + 1,
                )
            )
            if upd_res.rowcount == 0:
                result.stale_fencing_discards += 1
                await session.rollback()
                return

            if call.agent_id:
                await session.execute(
                    update(Agent)
                    .where(
                        Agent.id == call.agent_id,
                        or_(
                            Agent.current_call_id == call.id,
                            Agent.current_call_id.is_(None),
                        ),
                    )
                    .values(
                        status=AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value,
                        version=Agent.version + 1,
                    )
                )

            if call.borrower_id:
                await session.execute(
                    update(Borrower)
                    .where(Borrower.id == call.borrower_id)
                    .values(
                        status=BorrowerStatus.UNDER_RECONCILIATION.value,
                        reserved_until=None,
                        version=Borrower.version + 1,
                    )
                )

            await session.commit()
            result.calls_escalated += 1

    async def _sweep_orphaned_occupancy(
        self,
        result: RecoverySweepResult,
        current_time: datetime,
    ) -> None:
        """
        Sweep orphaned agent and borrower occupancy where bound call is in confirmed terminal state.
        """
        async with self.session_factory() as session:
            # 1. Sweep agents bound to terminal calls
            agent_stmt = (
                select(Agent.id, CallRecord.status)
                .join(CallRecord, Agent.current_call_id == CallRecord.id)
                .where(
                    Agent.current_call_id.is_not(None),
                    CallRecord.status.in_(TERMINAL_CALL_STATUSES),
                    Agent.status.in_([
                        AgentStatus.RESERVED.value,
                        AgentStatus.DIALING.value,
                        AgentStatus.BRIDGING.value,
                        AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value,
                    ]),
                )
                .limit(self.batch_size)
            )
            orphaned_agents = (await session.execute(agent_stmt)).all()

            for agent_id, _ in orphaned_agents:
                await session.execute(
                    update(Agent)
                    .where(Agent.id == agent_id)
                    .values(
                        status=AgentStatus.AVAILABLE.value,
                        current_call_id=None,
                        reserved_until=None,
                        bridge_lease_expires_at=None,
                        version=Agent.version + 1,
                    )
                )
                result.orphans_cleaned += 1

            await session.commit()

    async def start(self, interval_seconds: float = 5.0) -> None:
        """Start the background recovery loop."""
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._run_loop(interval_seconds))
        logger.info("RecoveryService daemon started with interval %ss", interval_seconds)

    async def stop(self) -> None:
        """Stop the background recovery loop cleanly."""
        if not self._running:
            return
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        logger.info("RecoveryService daemon stopped")

    async def _run_loop(self, interval_seconds: float) -> None:
        while self._running:
            try:
                await self.run_once()
            except Exception as exc:
                logger.error("Error in recovery loop iteration: %s", exc, exc_info=True)
            try:
                await asyncio.sleep(interval_seconds)
            except asyncio.CancelledError:
                break
