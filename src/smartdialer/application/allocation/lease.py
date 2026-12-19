"""Reservation lease management and reclamation service."""
from datetime import datetime, timezone, timedelta
from typing import Optional, List, Dict, Any

from sqlalchemy import select, update, and_, or_
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smartdialer.domain.enums import AgentStatus, BorrowerStatus, CallStatus, ACTIVE_CALL_STATUSES
from smartdialer.domain.models import Agent, Borrower, CallRecord
from smartdialer.application.allocation.result import LeaseReclamationResult


class ReservationLeaseService:
    """
    Manages time-bounded reservation leases, atomic lease renewals, safe releases,
    and reclamation sweeps for crashed workers.

    Invariants:
    1. Expired pre-dispatch reservations (call in RESERVED, dispatched_at IS NULL)
       are safely reclaimed: call -> CANCELLED, agent -> AVAILABLE, borrower -> PENDING.
    2. Stale reservation owners cannot overwrite or release newer reservations.
    3. Expiration MUST NOT silently release an agent or borrower associated with an
       active or uncertain provider call (e.g. SUBMISSION_UNKNOWN, RECONCILIATION_*,
       CANCEL_REQUESTED, RINGING, CONNECTED).
    """

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]):
        self.session_factory = session_factory

    async def renew_lease(
        self,
        call_id: int,
        agent_id: int,
        borrower_id: int,
        extension_seconds: float,
        now: Optional[datetime] = None,
    ) -> bool:
        """
        Atomically renew an unexpired reservation lease.
        Fails and returns False if the lease has already expired, been reclaimed,
        or if the caller is a stale reservation owner.
        """
        current_time = now or datetime.now(timezone.utc)
        new_expiry = current_time + timedelta(seconds=extension_seconds)

        async with self.session_factory() as session:
            try:
                # Verify CallRecord is still in RESERVED status
                call_res = await session.execute(
                    select(CallRecord.id)
                    .where(
                        CallRecord.id == call_id,
                        CallRecord.status == CallStatus.RESERVED.value,
                        CallRecord.agent_id == agent_id,
                        CallRecord.borrower_id == borrower_id,
                    )
                )
                if not call_res.scalar_one_or_none():
                    return False

                # Atomic conditional update on Agent (must still be RESERVED and unexpired)
                agent_res = await session.execute(
                    update(Agent)
                    .where(
                        Agent.id == agent_id,
                        Agent.status == AgentStatus.RESERVED.value,
                        Agent.current_call_id == call_id,
                        or_(
                            Agent.reserved_until.is_(None),
                            Agent.reserved_until >= current_time,
                        ),
                    )
                    .values(
                        reserved_until=new_expiry,
                        version=Agent.version + 1,
                    )
                )
                if agent_res.rowcount == 0:
                    await session.rollback()
                    return False

                # Atomic conditional update on Borrower (must still be RESERVED and unexpired)
                borrower_res = await session.execute(
                    update(Borrower)
                    .where(
                        Borrower.id == borrower_id,
                        Borrower.status == BorrowerStatus.RESERVED.value,
                        or_(
                            Borrower.reserved_until.is_(None),
                            Borrower.reserved_until >= current_time,
                        ),
                    )
                    .values(
                        reserved_until=new_expiry,
                        version=Borrower.version + 1,
                    )
                )
                if borrower_res.rowcount == 0:
                    await session.rollback()
                    return False

                await session.commit()
                return True
            except Exception:
                await session.rollback()
                return False

    async def release_reservation(
        self,
        call_id: int,
        agent_id: int,
        borrower_id: int,
        reason: str = "MANUAL_RELEASE",
        now: Optional[datetime] = None,
    ) -> bool:
        """
        Safely release a pre-dispatch reservation explicitly.
        Verifies ownership and current state. Stale reservation owners cannot release
        newer reservations.
        """
        current_time = now or datetime.now(timezone.utc)

        async with self.session_factory() as session:
            try:
                # Conditional update on CallRecord: must be RESERVED
                call_res = await session.execute(
                    update(CallRecord)
                    .where(
                        CallRecord.id == call_id,
                        CallRecord.status == CallStatus.RESERVED.value,
                        CallRecord.agent_id == agent_id,
                        CallRecord.borrower_id == borrower_id,
                    )
                    .values(
                        status=CallStatus.CANCELLED.value,
                        failure_reason=reason,
                        completed_at=current_time,
                        version=CallRecord.version + 1,
                    )
                )
                if call_res.rowcount == 0:
                    await session.rollback()
                    return False

                # Conditional update on Agent: must be RESERVED and bound to this call
                agent_res = await session.execute(
                    update(Agent)
                    .where(
                        Agent.id == agent_id,
                        Agent.status == AgentStatus.RESERVED.value,
                        Agent.current_call_id == call_id,
                    )
                    .values(
                        status=AgentStatus.AVAILABLE.value,
                        current_call_id=None,
                        reserved_until=None,
                        version=Agent.version + 1,
                    )
                )
                if agent_res.rowcount == 0:
                    await session.rollback()
                    return False

                # Conditional update on Borrower: must be RESERVED
                borrower_res = await session.execute(
                    update(Borrower)
                    .where(
                        Borrower.id == borrower_id,
                        Borrower.status == BorrowerStatus.RESERVED.value,
                    )
                    .values(
                        status=BorrowerStatus.PENDING.value,
                        reserved_until=None,
                        version=Borrower.version + 1,
                    )
                )
                if borrower_res.rowcount == 0:
                    await session.rollback()
                    return False

                await session.commit()
                return True
            except Exception:
                await session.rollback()
                return False

    async def reclaim_expired_leases(
        self,
        now: Optional[datetime] = None,
        chunk_size: int = 50,
    ) -> LeaseReclamationResult:
        """
        Sweep and reclaim expired reservation leases.

        Pre-dispatch reservations (status='RESERVED', dispatched_at IS NULL, reserved_until <= now)
        are cancelled and their agents/borrowers safely released.

        CRITICAL SAFETY RULE:
        If a call was dispatched or is in an uncertain state (SUBMISSION_UNKNOWN,
        RECONCILIATION_REQUIRED, RECONCILIATION_ESCALATED, CANCEL_REQUESTED),
        lease expiration NEVER releases the agent to AVAILABLE. The agent is quarantined
        in AGENT_OCCUPANCY_UNKNOWN.
        """
        current_time = now or datetime.now(timezone.utc)
        reclaimed_calls = 0
        reclaimed_agents = 0
        reclaimed_borrowers = 0
        quarantined_agents = 0
        details: List[Dict[str, Any]] = []

        # 1. Sweep expired calls in RESERVED status (pre-dispatch worker crashes)
        async with self.session_factory() as session:
            # Query candidate calls in RESERVED where agent or borrower lease expired
            stmt = (
                select(CallRecord.id, CallRecord.agent_id, CallRecord.borrower_id, CallRecord.dispatched_at)
                .join(Agent, CallRecord.agent_id == Agent.id)
                .join(Borrower, CallRecord.borrower_id == Borrower.id)
                .where(
                    CallRecord.status == CallStatus.RESERVED.value,
                    CallRecord.dispatched_at.is_(None),
                    or_(
                        and_(Agent.reserved_until.is_not(None), Agent.reserved_until <= current_time),
                        and_(Borrower.reserved_until.is_not(None), Borrower.reserved_until <= current_time),
                    ),
                )
                .limit(chunk_size)
            )
            expired_calls = (await session.execute(stmt)).all()

        for call_id, agent_id, borrower_id, dispatched_at in expired_calls:
            if dispatched_at is not None:
                # Call was dispatched to provider! Do NOT release as pre-dispatch crash.
                continue

            async with self.session_factory() as session:
                try:
                    # Atomic reclaim transaction for pre-dispatch call
                    call_res = await session.execute(
                        update(CallRecord)
                        .where(
                            CallRecord.id == call_id,
                            CallRecord.status == CallStatus.RESERVED.value,
                            CallRecord.dispatched_at.is_(None),
                        )
                        .values(
                            status=CallStatus.CANCELLED.value,
                            failure_reason="RESERVATION_LEASE_EXPIRED",
                            completed_at=current_time,
                            version=CallRecord.version + 1,
                        )
                    )
                    if call_res.rowcount == 0:
                        await session.rollback()
                        continue

                    # Release Agent
                    agent_res = await session.execute(
                        update(Agent)
                        .where(
                            Agent.id == agent_id,
                            Agent.status == AgentStatus.RESERVED.value,
                            Agent.current_call_id == call_id,
                        )
                        .values(
                            status=AgentStatus.AVAILABLE.value,
                            current_call_id=None,
                            reserved_until=None,
                            version=Agent.version + 1,
                        )
                    )

                    # Release Borrower
                    borrower_res = await session.execute(
                        update(Borrower)
                        .where(
                            Borrower.id == borrower_id,
                            Borrower.status == BorrowerStatus.RESERVED.value,
                        )
                        .values(
                            status=BorrowerStatus.PENDING.value,
                            reserved_until=None,
                            version=Borrower.version + 1,
                        )
                    )

                    await session.commit()
                    reclaimed_calls += 1
                    if agent_res.rowcount > 0:
                        reclaimed_agents += 1
                    if borrower_res.rowcount > 0:
                        reclaimed_borrowers += 1

                    details.append({
                        "call_id": call_id,
                        "agent_id": agent_id,
                        "borrower_id": borrower_id,
                        "status": "RECLAIMED_PRE_DISPATCH",
                    })
                except Exception:
                    await session.rollback()

        # 2. Sweep standalone expired agent reservations
        # Post-dispatch or uncertain calls MUST NOT release agent to AVAILABLE!
        uncertain_call_statuses = {
            CallStatus.SUBMISSION_UNKNOWN.value,
            CallStatus.RECONCILIATION_REQUIRED.value,
            CallStatus.RECONCILIATION_ESCALATED.value,
            CallStatus.CANCEL_REQUESTED.value,
        }
        post_dispatch_active_statuses = {
            CallStatus.INITIATED.value,
            CallStatus.RINGING.value,
            CallStatus.ANSWERED.value,
            CallStatus.BRIDGING.value,
            CallStatus.CONNECTED.value,
        }

        async with self.session_factory() as session:
            agent_stmt = (
                select(Agent.id, Agent.current_call_id)
                .where(
                    Agent.status == AgentStatus.RESERVED.value,
                    Agent.reserved_until.is_not(None),
                    Agent.reserved_until <= current_time,
                )
                .limit(chunk_size)
            )
            expired_agents = (await session.execute(agent_stmt)).all()

        for agent_id, current_call_id in expired_agents:
            async with self.session_factory() as session:
                try:
                    if current_call_id is not None:
                        call_res = await session.execute(
                            select(CallRecord.status, CallRecord.dispatched_at)
                            .where(CallRecord.id == current_call_id)
                        )
                        call_info = call_res.first()

                        if call_info:
                            c_status, dispatched_at = call_info

                            # Critical Invariant 1: Uncertain call -> Quarantine agent
                            if c_status in uncertain_call_statuses:
                                q_res = await session.execute(
                                    update(Agent)
                                    .where(
                                        Agent.id == agent_id,
                                        Agent.status == AgentStatus.RESERVED.value,
                                        Agent.reserved_until <= current_time,
                                    )
                                    .values(
                                        status=AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value,
                                        version=Agent.version + 1,
                                    )
                                )
                                if q_res.rowcount > 0:
                                    await session.commit()
                                    quarantined_agents += 1
                                    details.append({
                                        "agent_id": agent_id,
                                        "call_id": current_call_id,
                                        "status": "QUARANTINED_UNCERTAIN_CALL",
                                    })
                                continue

                            # Critical Invariant 2: Active post-dispatch call -> DO NOT release agent!
                            if c_status in post_dispatch_active_statuses or dispatched_at is not None:
                                continue

                    # If no active/uncertain/post-dispatch call, safely release orphan to AVAILABLE
                    clean_res = await session.execute(
                        update(Agent)
                        .where(
                            Agent.id == agent_id,
                            Agent.status == AgentStatus.RESERVED.value,
                            Agent.reserved_until <= current_time,
                        )
                        .values(
                            status=AgentStatus.AVAILABLE.value,
                            current_call_id=None,
                            reserved_until=None,
                            version=Agent.version + 1,
                        )
                    )
                    if clean_res.rowcount > 0:
                        await session.commit()
                        reclaimed_agents += 1
                        details.append({
                            "agent_id": agent_id,
                            "status": "RECLAIMED_ORPHAN_AGENT",
                        })
                except Exception:
                    await session.rollback()

        # 3. Sweep standalone expired borrower reservations
        # Post-dispatch or uncertain calls MUST NOT release borrower to PENDING!
        async with self.session_factory() as session:
            borrower_stmt = (
                select(Borrower.id)
                .where(
                    Borrower.status == BorrowerStatus.RESERVED.value,
                    Borrower.reserved_until.is_not(None),
                    Borrower.reserved_until <= current_time,
                )
                .limit(chunk_size)
            )
            expired_borrowers = (await session.execute(borrower_stmt)).all()

        for (borrower_id,) in expired_borrowers:
            async with self.session_factory() as session:
                try:
                    # Check if borrower has an active or uncertain call
                    call_res = await session.execute(
                        select(CallRecord.status, CallRecord.dispatched_at)
                        .where(CallRecord.borrower_id == borrower_id)
                        .order_by(CallRecord.id.desc())
                        .limit(1)
                    )
                    call_info = call_res.first()

                    if call_info:
                        c_status, dispatched_at = call_info

                        # Critical Invariant 3: Uncertain call -> Quarantine borrower to UNDER_RECONCILIATION
                        if c_status in uncertain_call_statuses:
                            q_b = await session.execute(
                                update(Borrower)
                                .where(
                                    Borrower.id == borrower_id,
                                    Borrower.status == BorrowerStatus.RESERVED.value,
                                    Borrower.reserved_until <= current_time,
                                )
                                .values(
                                    status=BorrowerStatus.UNDER_RECONCILIATION.value,
                                    version=Borrower.version + 1,
                                )
                            )
                            if q_b.rowcount > 0:
                                await session.commit()
                                details.append({
                                    "borrower_id": borrower_id,
                                    "status": "QUARANTINED_BORROWER_UNDER_RECONCILIATION",
                                })
                            continue

                        # Critical Invariant 4: Active post-dispatch call -> DO NOT release borrower to PENDING!
                        if c_status in post_dispatch_active_statuses or dispatched_at is not None:
                            continue

                    # If no active/uncertain/post-dispatch call, safely release orphan borrower to PENDING
                    b_res = await session.execute(
                        update(Borrower)
                        .where(
                            Borrower.id == borrower_id,
                            Borrower.status == BorrowerStatus.RESERVED.value,
                            Borrower.reserved_until <= current_time,
                        )
                        .values(
                            status=BorrowerStatus.PENDING.value,
                            reserved_until=None,
                            version=Borrower.version + 1,
                        )
                    )
                    if b_res.rowcount > 0:
                        await session.commit()
                        reclaimed_borrowers += 1
                        details.append({
                            "borrower_id": borrower_id,
                            "status": "RECLAIMED_ORPHAN_BORROWER",
                        })
                except Exception:
                    await session.rollback()

        return LeaseReclamationResult(
            reclaimed_calls_count=reclaimed_calls,
            reclaimed_agents_count=reclaimed_agents,
            reclaimed_borrowers_count=reclaimed_borrowers,
            quarantined_agents_count=quarantined_agents,
            details=details,
        )
