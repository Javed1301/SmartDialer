"""CallAllocator implementing concurrency-safe, atomic agent and borrower reservations."""
import asyncio
from datetime import datetime, timezone, timedelta
import json
import random
from typing import Optional, List
import uuid

from sqlalchemy import select, update, func, or_
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smartdialer.domain.enums import (
    AgentStatus,
    BorrowerStatus,
    CallStatus,
    CampaignStatus,
    OutboxStatus,
    ACTIVE_CALL_STATUSES,
)
from smartdialer.domain.models import Agent, Borrower, Campaign, CallRecord, OutboxEvent
from smartdialer.application.allocation.result import AllocationResult, LeaseReclamationResult
from smartdialer.application.allocation.lease import ReservationLeaseService


class CallAllocator:
    """
    Transaction-safe CallAllocator responsible for:
    1. Selecting an eligible AVAILABLE agent.
    2. Selecting an eligible borrower using deterministic ranking.
    3. Atomically reserving both resources in a single database transaction.
    4. Creating the corresponding CallRecord in RESERVED status.
    5. Persisting time-bounded reservation expiration timestamps (reserved_until).
    6. Returning structured AllocationResult.
    7. Handling concurrency conflicts and lock contention safely.

    Lock Hierarchy & Atomicity:
    All modifications occur in a single ACID transaction.
    If Agent CAS fails -> transaction rolls back.
    If Borrower CAS fails -> transaction rolls back (agent returned to AVAILABLE).
    If Call creation fails -> transaction rolls back.
    No partial reservations or orphan calls are ever committed.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        default_lease_seconds: float = 30.0,
        default_heartbeat_window_seconds: float = 45.0,
        default_max_attempts: int = 3,
        max_retries: int = 3,
        retry_backoff_ms: float = 25.0,
    ):
        self.session_factory = session_factory
        self.default_lease_seconds = default_lease_seconds
        self.default_heartbeat_window_seconds = default_heartbeat_window_seconds
        self.default_max_attempts = default_max_attempts
        self.max_retries = max_retries
        self.retry_backoff_ms = retry_backoff_ms
        self.lease_service = ReservationLeaseService(session_factory)

    async def allocate(
        self,
        campaign_id: int,
        agent_id: Optional[int] = None,
        borrower_id: Optional[int] = None,
        lease_duration_seconds: Optional[float] = None,
        now: Optional[datetime] = None,
        idempotency_key: Optional[str] = None,
        retry_on_conflict: bool = False,
    ) -> AllocationResult:
        """
        Atomically reserve an eligible Agent and Borrower and create CallRecord.

        Args:
            campaign_id: Target campaign id.
            agent_id: Optional specific agent id. If None, auto-selects first eligible AVAILABLE agent.
            borrower_id: Optional specific borrower id. If None, auto-selects top candidate lead.
            lease_duration_seconds: Lease TTL in seconds. Defaults to default_lease_seconds (30s).
            now: Optional current timestamp (UTC).
            idempotency_key: Optional explicit idempotency key.
            retry_on_conflict: If True, retries on transient concurrency lock conflicts.
        """
        retries_remaining = self.max_retries if retry_on_conflict else 0
        attempt = 0

        while True:
            attempt += 1
            result = await self._execute_allocation_attempt(
                campaign_id=campaign_id,
                agent_id=agent_id,
                borrower_id=borrower_id,
                lease_duration_seconds=lease_duration_seconds,
                now=now,
                idempotency_key=idempotency_key,
                retry_count=attempt - 1,
            )

            if result.success:
                return result

            # Check if failure is retryable (lock contention / CAS conflict when auto-selecting)
            retryable_reasons = {
                "CONCURRENCY_LOCK_CONFLICT",
                "AGENT_CAS_FAILED",
                "BORROWER_CAS_FAILED",
            }
            if (
                result.failure_reason in retryable_reasons
                and retries_remaining > 0
            ):
                retries_remaining -= 1
                backoff_s = (self.retry_backoff_ms / 1000.0) * (2 ** (attempt - 1)) + random.uniform(0.005, 0.02)
                await asyncio.sleep(backoff_s)
                continue

            return result

    async def _execute_allocation_attempt(
        self,
        campaign_id: int,
        agent_id: Optional[int],
        borrower_id: Optional[int],
        lease_duration_seconds: Optional[float],
        now: Optional[datetime],
        idempotency_key: Optional[str],
        retry_count: int,
    ) -> AllocationResult:
        current_time = now or datetime.now(timezone.utc)
        lease_secs = lease_duration_seconds if lease_duration_seconds is not None else self.default_lease_seconds
        lease_expiry = current_time + timedelta(seconds=lease_secs)
        heartbeat_cutoff = current_time - timedelta(seconds=self.default_heartbeat_window_seconds)

        async with self.session_factory() as session:
            try:
                # 1. Validate Campaign status & concurrency limits with atomic row locking
                is_pg = session.bind.dialect.name == "postgresql"
                if is_pg:
                    # PostgreSQL: Acquire row lock on Campaign to serialize concurrent allocations
                    campaign_res = await session.execute(
                        select(Campaign).where(Campaign.id == campaign_id).with_for_update()
                    )
                    campaign = campaign_res.scalar_one_or_none()
                    if not campaign:
                        return AllocationResult(
                            success=False,
                            campaign_id=campaign_id,
                            failure_reason="CAMPAIGN_NOT_FOUND",
                            retry_count=retry_count,
                        )
                    if campaign.status != CampaignStatus.ACTIVE.value:
                        return AllocationResult(
                            success=False,
                            campaign_id=campaign_id,
                            failure_reason="CAMPAIGN_NOT_ACTIVE",
                            retry_count=retry_count,
                        )
                else:
                    # SQLite: Acquire write lock before checking concurrency limit and verify ACTIVE status atomically
                    lock_res = await session.execute(
                        update(Campaign)
                        .where(Campaign.id == campaign_id, Campaign.status == CampaignStatus.ACTIVE.value)
                        .values(version=Campaign.version + 1)
                    )
                    if lock_res.rowcount == 0:
                        camp = await session.get(Campaign, campaign_id)
                        reason = "CAMPAIGN_NOT_FOUND" if not camp else "CAMPAIGN_NOT_ACTIVE"
                        await session.rollback()
                        return AllocationResult(
                            success=False,
                            campaign_id=campaign_id,
                            failure_reason=reason,
                            retry_count=retry_count,
                        )
                    campaign = await session.get(Campaign, campaign_id)

                max_attempts = campaign.max_attempts_per_borrower or self.default_max_attempts

                if campaign.max_concurrent_calls > 0:
                    active_calls_res = await session.execute(
                        select(func.count(CallRecord.id))
                        .where(
                            CallRecord.campaign_id == campaign_id,
                            CallRecord.status.in_(ACTIVE_CALL_STATUSES),
                        )
                    )
                    active_count = active_calls_res.scalar_one()
                    if active_count >= campaign.max_concurrent_calls:
                        await session.rollback()
                        return AllocationResult(
                            success=False,
                            campaign_id=campaign_id,
                            failure_reason="MAX_CONCURRENT_CALLS_EXCEEDED",
                            retry_count=retry_count,
                        )

                # 2. Select eligible AVAILABLE Agent
                target_agent_id = agent_id
                if target_agent_id is None:
                    agent_select_stmt = (
                        select(Agent.id)
                        .where(
                            or_(Agent.campaign_id == campaign_id, Agent.campaign_id.is_(None)),
                            Agent.status == AgentStatus.AVAILABLE.value,
                            Agent.last_heartbeat_at.is_not(None),
                            Agent.last_heartbeat_at >= heartbeat_cutoff,
                        )
                        .order_by(
                            Agent.last_heartbeat_at.asc().nulls_first(),
                            Agent.id.asc(),
                        )
                        .limit(1)
                    )
                    target_agent_id = (await session.execute(agent_select_stmt)).scalar_one_or_none()

                    if target_agent_id is None:
                        return AllocationResult(
                            success=False,
                            campaign_id=campaign_id,
                            failure_reason="NO_AVAILABLE_AGENTS",
                            retry_count=retry_count,
                        )

                # 3. Atomic Conditional Agent Reservation (CAS)
                # Invariant: Must be AVAILABLE with fresh heartbeat
                agent_update_stmt = (
                    update(Agent)
                    .where(
                        Agent.id == target_agent_id,
                        Agent.status == AgentStatus.AVAILABLE.value,
                        Agent.last_heartbeat_at.is_not(None),
                        Agent.last_heartbeat_at >= heartbeat_cutoff,
                    )
                    .values(
                        status=AgentStatus.RESERVED.value,
                        reserved_until=lease_expiry,
                        version=Agent.version + 1,
                    )
                )
                agent_res = await session.execute(agent_update_stmt)
                if agent_res.rowcount == 0:
                    await session.rollback()
                    return AllocationResult(
                        success=False,
                        campaign_id=campaign_id,
                        agent_id=target_agent_id,
                        failure_reason="AGENT_CAS_FAILED",
                        retry_count=retry_count,
                    )

                # 4. Select eligible Borrower lead (Deterministic prioritization)
                target_borrower_id = borrower_id
                attempt_count = 0
                target_phone = "+15550000000"

                if target_borrower_id is None:
                    borrower_select_stmt = (
                        select(Borrower.id, Borrower.attempt_count, Borrower.phone_number)
                        .where(
                            Borrower.campaign_id == campaign_id,
                            Borrower.status == BorrowerStatus.PENDING.value,
                            or_(
                                Borrower.cooldown_until.is_(None),
                                Borrower.cooldown_until < current_time,
                            ),
                            Borrower.attempt_count < max_attempts,
                        )
                        .order_by(
                            Borrower.attempt_count.asc(),
                            Borrower.last_attempt_at.asc().nulls_first(),
                            Borrower.id.asc(),
                        )
                        .limit(1)
                    )
                    borrower_row = (await session.execute(borrower_select_stmt)).first()

                    if not borrower_row:
                        # Rollback Agent reservation immediately!
                        await session.rollback()
                        return AllocationResult(
                            success=False,
                            campaign_id=campaign_id,
                            agent_id=target_agent_id,
                            failure_reason="NO_ELIGIBLE_BORROWERS",
                            retry_count=retry_count,
                        )

                    target_borrower_id, attempt_count, target_phone = borrower_row
                else:
                    b_row = (await session.execute(
                        select(Borrower.attempt_count, Borrower.phone_number).where(Borrower.id == target_borrower_id)
                    )).first()
                    if b_row:
                        attempt_count = b_row[0]
                        target_phone = b_row[1]

                # 5. Atomic Conditional Borrower Reservation (CAS)
                # Invariant: Must be PENDING, cooldown elapsed, and attempts remaining
                borrower_update_stmt = (
                    update(Borrower)
                    .where(
                        Borrower.id == target_borrower_id,
                        Borrower.status == BorrowerStatus.PENDING.value,
                        or_(
                            Borrower.cooldown_until.is_(None),
                            Borrower.cooldown_until < current_time,
                        ),
                        Borrower.attempt_count < max_attempts,
                    )
                    .values(
                        status=BorrowerStatus.RESERVED.value,
                        reserved_until=lease_expiry,
                        version=Borrower.version + 1,
                    )
                )
                borrower_res = await session.execute(borrower_update_stmt)
                if borrower_res.rowcount == 0:
                    # Rollback both agent and borrower reservations immediately!
                    await session.rollback()
                    return AllocationResult(
                        success=False,
                        campaign_id=campaign_id,
                        agent_id=target_agent_id,
                        borrower_id=target_borrower_id,
                        failure_reason="BORROWER_CAS_FAILED",
                        retry_count=retry_count,
                    )

                # 6. Create CallRecord in RESERVED status
                call_key = idempotency_key or f"call_{campaign_id}_{target_borrower_id}_{attempt_count + 1}_{uuid.uuid4().hex[:12]}"
                provider_name = getattr(campaign, "provider_name", None) or "mock_a"
                call = CallRecord(
                    campaign_id=campaign_id,
                    borrower_id=target_borrower_id,
                    agent_id=target_agent_id,
                    status=CallStatus.RESERVED.value,
                    idempotency_key=call_key,
                    provider_name=provider_name,
                )
                session.add(call)
                await session.flush()

                # Link current_call_id on Agent
                await session.execute(
                    update(Agent)
                    .where(Agent.id == target_agent_id)
                    .values(current_call_id=call.id)
                )

                # 7. Create corresponding OutboxEvent in PENDING status atomically
                outbox_payload = {
                    "call_id": call.id,
                    "campaign_id": campaign_id,
                    "borrower_id": target_borrower_id,
                    "agent_id": target_agent_id,
                    "phone_number": target_phone,
                    "idempotency_key": call_key,
                    "provider_name": provider_name,
                }
                outbox_event = OutboxEvent(
                    aggregate_type="call",
                    aggregate_id=str(call.id),
                    event_type="DISPATCH_CALL",
                    payload=json.dumps(outbox_payload),
                    status=OutboxStatus.PENDING.value,
                    retry_count=0,
                )
                session.add(outbox_event)
                await session.flush()

                # Atomic commit of all four operations (Agent + Borrower + CallRecord + OutboxEvent)
                await session.commit()

                return AllocationResult(
                    success=True,
                    call_id=call.id,
                    agent_id=target_agent_id,
                    borrower_id=target_borrower_id,
                    campaign_id=campaign_id,
                    idempotency_key=call_key,
                    outbox_event_id=outbox_event.id,
                    reserved_until=lease_expiry,
                    retry_count=retry_count,
                )

            except IntegrityError as exc:
                # Active-call partial unique index or idempotency key collision
                await session.rollback()
                return AllocationResult(
                    success=False,
                    campaign_id=campaign_id,
                    agent_id=target_agent_id if 'target_agent_id' in locals() else agent_id,
                    borrower_id=target_borrower_id if 'target_borrower_id' in locals() else borrower_id,
                    failure_reason="INTEGRITY_VIOLATION",
                    error_message=str(exc),
                    retry_count=retry_count,
                )
            except OperationalError as exc:
                # SQLite lock contention / database busy
                await session.rollback()
                return AllocationResult(
                    success=False,
                    campaign_id=campaign_id,
                    agent_id=target_agent_id if 'target_agent_id' in locals() else agent_id,
                    borrower_id=target_borrower_id if 'target_borrower_id' in locals() else borrower_id,
                    failure_reason="CONCURRENCY_LOCK_CONFLICT",
                    error_message=str(exc),
                    retry_count=retry_count,
                )
            except Exception as exc:
                await session.rollback()
                return AllocationResult(
                    success=False,
                    campaign_id=campaign_id,
                    agent_id=target_agent_id if 'target_agent_id' in locals() else agent_id,
                    borrower_id=target_borrower_id if 'target_borrower_id' in locals() else borrower_id,
                    failure_reason="ALLOCATION_ERROR",
                    error_message=str(exc),
                    retry_count=retry_count,
                )

    async def allocate_batch(
        self,
        campaign_id: int,
        count: int,
        lease_duration_seconds: Optional[float] = None,
        now: Optional[datetime] = None,
    ) -> List[AllocationResult]:
        """
        Allocate up to `count` calls for the given campaign.
        Each allocation executes in its own distinct, atomic transaction.
        """
        results: List[AllocationResult] = []
        for _ in range(count):
            res = await self.allocate(
                campaign_id=campaign_id,
                lease_duration_seconds=lease_duration_seconds,
                now=now,
            )
            results.append(res)
            if not res.success:
                # Stop if no agents or borrowers available
                if res.failure_reason in {"NO_AVAILABLE_AGENTS", "NO_ELIGIBLE_BORROWERS", "MAX_CONCURRENT_CALLS_EXCEEDED"}:
                    break
        return results

    async def reclaim_expired_leases(
        self,
        now: Optional[datetime] = None,
        chunk_size: int = 50,
    ) -> LeaseReclamationResult:
        """Delegate to ReservationLeaseService."""
        return await self.lease_service.reclaim_expired_leases(now=now, chunk_size=chunk_size)

    async def renew_lease(
        self,
        call_id: int,
        agent_id: int,
        borrower_id: int,
        extension_seconds: float,
        now: Optional[datetime] = None,
    ) -> bool:
        """Delegate to ReservationLeaseService."""
        return await self.lease_service.renew_lease(
            call_id=call_id,
            agent_id=agent_id,
            borrower_id=borrower_id,
            extension_seconds=extension_seconds,
            now=now,
        )

    async def release_reservation(
        self,
        call_id: int,
        agent_id: int,
        borrower_id: int,
        reason: str = "MANUAL_RELEASE",
        now: Optional[datetime] = None,
    ) -> bool:
        """Delegate to ReservationLeaseService."""
        return await self.lease_service.release_reservation(
            call_id=call_id,
            agent_id=agent_id,
            borrower_id=borrower_id,
            reason=reason,
            now=now,
        )
