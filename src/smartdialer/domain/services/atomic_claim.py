"""Atomic Call + Agent Claim Service ensuring all-or-nothing CAS invariants and safe non-premature cancellation."""
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from typing import Optional, Callable, Awaitable
import uuid

from sqlalchemy import update, select, func
from sqlalchemy.exc import OperationalError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smartdialer.domain.enums import AgentStatus, CallStatus, CancellationOutcome
from smartdialer.domain.models.agent import Agent
from smartdialer.domain.models.call import CallRecord


@dataclass(frozen=True)
class ClaimResult:
    """Outcome of attempting an atomic Call + Agent bridge claim."""
    success: bool
    status: str  # CLAIM_SUCCEEDED, CANCEL_REQUESTED, SAFETY_ABANDONED_CONFIRMED, RECONCILIATION_REQUIRED, ALREADY_CLAIMED_OR_TERMINAL
    call_id: int
    agent_id: Optional[int]
    provider_call_id: Optional[str] = None
    bridge_idempotency_key: Optional[str] = None
    reason: str = ""


class AtomicBridgeClaimService:
    """
    Enforces atomic all-or-nothing CAS across Call and Agent entities during ANSWERED-to-BRIDGING transitions.

    Invariant:
    If the Agent CAS fails (e.g. agent disconnected, heartbeat stale, or occupied by another task),
    the Call update to BRIDGING MUST roll back immediately.
    The call MUST NOT enter terminal CANCELLED merely because cancellation was requested.
    It enters CANCEL_REQUESTED and remains in the active-call partial unique index until
    provider termination is definitively confirmed.
    """

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]):
        self.session_factory = session_factory

    async def execute_bridge_claim(
        self,
        call_id: int,
        agent_id: int,
        heartbeat_window_seconds: float = 45.0,
        lease_duration_seconds: float = 15.0,
        now: Optional[datetime] = None,
        cancellation_provider: Optional[Callable[[str], Awaitable[CancellationOutcome]]] = None,
    ) -> ClaimResult:
        current_time = now or datetime.now(timezone.utc)
        heartbeat_cutoff = current_time - timedelta(seconds=heartbeat_window_seconds)
        lease_expiry = current_time + timedelta(seconds=lease_duration_seconds)
        bridge_key_fallback = f"bridge_{call_id}_{agent_id}_{uuid.uuid4().hex[:8]}"

        # Step 1: Attempt Atomic Call + Agent Claim inside a SINGLE database transaction
        try:
            async with self.session_factory() as session:
                # Atomic CAS 1: Call must be in an answerable state and bound to this agent
                call_stmt = (
                    update(CallRecord)
                    .where(
                        CallRecord.id == call_id,
                        CallRecord.status.in_([
                            CallStatus.RINGING.value,
                            CallStatus.INITIATED.value,
                            CallStatus.SUBMISSION_UNKNOWN.value,
                            CallStatus.RECONCILIATION_REQUIRED.value,
                            CallStatus.ANSWERED.value,
                        ]),
                        CallRecord.agent_id == agent_id,
                    )
                    .values(
                        status=CallStatus.BRIDGING.value,
                        bridge_idempotency_key=func.coalesce(
                            CallRecord.bridge_idempotency_key,
                            bridge_key_fallback
                        ),
                        bridge_lease_expires_at=lease_expiry,
                        version=CallRecord.version + 1,
                    )
                    .returning(
                        CallRecord.agent_id,
                        CallRecord.provider_call_id,
                        CallRecord.bridge_idempotency_key,
                    )
                )

                call_res = await session.execute(call_stmt)
                call_row = call_res.first()

                if not call_row:
                    # Call is already claimed or terminal
                    return ClaimResult(
                        success=False,
                        status="ALREADY_CLAIMED_OR_TERMINAL",
                        call_id=call_id,
                        agent_id=agent_id,
                        reason="Call was not in an answerable state or agent_id did not match.",
                    )

                claimed_agent_id, provider_call_id, bridge_key = call_row

                # Atomic CAS 2: In the EXACT SAME transaction, claim the Agent row.
                agent_stmt = (
                    update(Agent)
                    .where(
                        Agent.id == agent_id,
                        Agent.status.in_([
                            AgentStatus.DIALING.value,
                            AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value,
                        ]),
                        Agent.current_call_id == call_id,
                        Agent.last_heartbeat_at >= heartbeat_cutoff,
                    )
                    .values(
                        status=AgentStatus.BRIDGING.value,
                        bridge_lease_expires_at=lease_expiry,
                        version=Agent.version + 1,
                    )
                    .returning(Agent.id)
                )

                agent_res = await session.execute(agent_stmt)
                agent_row = agent_res.first()

                if not agent_row:
                    # CRITICAL INVARIANT 1: FAILED AGENT CAS!
                    # Roll back the Call CAS immediately so call is NOT left in BRIDGING!
                    await session.rollback()

                    # Step 2: Mark Call as CANCEL_REQUESTED (NOT CANCELLED!) in an isolated transaction.
                    # Quarantine agent in AGENT_OCCUPANCY_UNKNOWN if it was bound to this call.
                    async with self.session_factory() as cancel_session:
                        await cancel_session.execute(
                            update(CallRecord)
                            .where(CallRecord.id == call_id)
                            .values(
                                status=CallStatus.CANCEL_REQUESTED.value,
                                failure_reason="SAFETY_ABANDONED_AGENT_UNAVAILABLE_AT_BRIDGE",
                            )
                        )
                        # Ensure agent is not marked AVAILABLE merely because cancellation was requested
                        await cancel_session.execute(
                            update(Agent)
                            .where(
                                Agent.id == agent_id,
                                Agent.current_call_id == call_id,
                                Agent.status.notin_([AgentStatus.PAUSED.value, AgentStatus.OFFLINE.value]),
                            )
                            .values(status=AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value)
                        )
                        await cancel_session.commit()

                    # Step 3: Initiate post-commit provider cancellation if a provider is configured
                    outcome = CancellationOutcome.ACCEPTED_PENDING_CONFIRMATION
                    if cancellation_provider and provider_call_id:
                        outcome = await cancellation_provider(provider_call_id)

                    if outcome == CancellationOutcome.CONFIRMED_TERMINATED:
                        await self.handle_cancellation_confirmation(call_id=call_id, agent_id=agent_id)
                        return ClaimResult(
                            success=False,
                            status="SAFETY_ABANDONED_CONFIRMED",
                            call_id=call_id,
                            agent_id=agent_id,
                            provider_call_id=provider_call_id,
                            bridge_idempotency_key=bridge_key,
                            reason="Agent CAS failed; provider confirmed call definitively terminated.",
                        )
                    elif outcome in {CancellationOutcome.TIMEOUT, CancellationOutcome.UNKNOWN_ERROR}:
                        await self.handle_cancellation_timeout(call_id=call_id, agent_id=agent_id)
                        return ClaimResult(
                            success=False,
                            status="RECONCILIATION_REQUIRED",
                            call_id=call_id,
                            agent_id=agent_id,
                            provider_call_id=provider_call_id,
                            bridge_idempotency_key=bridge_key,
                            reason="Agent CAS failed; cancellation timed out or outcome unknown; moved to reconciliation.",
                        )
                    else:
                        # Cancellation accepted but termination pending (e.g. HTTP 202)
                        return ClaimResult(
                            success=False,
                            status="CANCEL_REQUESTED",
                            call_id=call_id,
                            agent_id=agent_id,
                            provider_call_id=provider_call_id,
                            bridge_idempotency_key=bridge_key,
                            reason="Agent CAS failed; cancellation requested; awaiting confirmed carrier termination.",
                        )

                # Both CAS updates succeeded atomically within the same transaction!
                await session.commit()

                return ClaimResult(
                    success=True,
                    status="CLAIM_SUCCEEDED",
                    call_id=call_id,
                    agent_id=agent_id,
                    provider_call_id=provider_call_id,
                    bridge_idempotency_key=bridge_key,
                    reason="Both Call and Agent atomically claimed in BRIDGING state.",
                )

        except OperationalError as oe:
            return ClaimResult(
                success=False,
                status="ALREADY_CLAIMED_OR_TERMINAL",
                call_id=call_id,
                agent_id=agent_id,
                reason=f"Concurrency lock contention: {str(oe)}",
            )

    async def handle_cancellation_confirmation(self, call_id: int, agent_id: Optional[int]) -> bool:
        """
        Transition call from CANCEL_REQUESTED / RECONCILIATION_* to confirmed terminal CANCELLED.
        Releases the agent from quarantine to AVAILABLE if healthy.
        """
        async with self.session_factory() as session:
            # Update call to terminal CANCELLED
            call_res = await session.execute(
                update(CallRecord)
                .where(
                    CallRecord.id == call_id,
                    CallRecord.status.in_([
                        CallStatus.CANCEL_REQUESTED.value,
                        CallStatus.RECONCILIATION_REQUIRED.value,
                        CallStatus.RECONCILIATION_ESCALATED.value,
                        CallStatus.SUBMISSION_UNKNOWN.value,
                    ]),
                )
                .values(
                    status=CallStatus.CANCELLED.value,
                    completed_at=func.now(),
                )
                .returning(CallRecord.agent_id)
            )
            row = call_res.first()
            if not row:
                return False  # Already terminal or not in cancellable state

            bound_agent_id = row[0] or agent_id

            # If agent was held for this call, release to AVAILABLE
            if bound_agent_id:
                await session.execute(
                    update(Agent)
                    .where(
                        Agent.id == bound_agent_id,
                        Agent.current_call_id == call_id,
                        Agent.status.in_([
                            AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value,
                            AgentStatus.DIALING.value,
                        ]),
                    )
                    .values(
                        status=AgentStatus.AVAILABLE.value,
                        current_call_id=None,
                        bridge_lease_expires_at=None,
                        reserved_until=None,
                    )
                )

            await session.commit()
            return True

    async def handle_cancellation_timeout(self, call_id: int, agent_id: Optional[int]) -> bool:
        """
        Transition call from CANCEL_REQUESTED to RECONCILIATION_REQUIRED when cancellation times out
        or provider returns an unknown outcome.
        Maintains active-agent uniqueness protection and keeps agent in quarantine.
        """
        async with self.session_factory() as session:
            await session.execute(
                update(CallRecord)
                .where(
                    CallRecord.id == call_id,
                    CallRecord.status == CallStatus.CANCEL_REQUESTED.value,
                )
                .values(
                    status=CallStatus.RECONCILIATION_REQUIRED.value,
                    failure_reason="CANCELLATION_TIMEOUT_RECONCILIATION_REQUIRED",
                )
            )

            # Ensure agent remains in quarantine
            if agent_id:
                await session.execute(
                    update(Agent)
                    .where(
                        Agent.id == agent_id,
                        Agent.current_call_id == call_id,
                        Agent.status != AgentStatus.PAUSED.value,
                        Agent.status != AgentStatus.OFFLINE.value,
                    )
                    .values(status=AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value)
                )

            await session.commit()
            return True
