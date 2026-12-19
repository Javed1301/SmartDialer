"""Concurrency tests verifying competing assignments cannot both succeed."""
import asyncio
from datetime import datetime, timezone

import pytest
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smartdialer.domain.enums import AgentStatus, CallStatus
from smartdialer.domain.models import Agent, Borrower, CallRecord, Campaign
from smartdialer.domain.services.atomic_claim import AtomicBridgeClaimService


@pytest.mark.asyncio
async def test_concurrent_competing_active_call_insertions_single_winner(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_borrower: Borrower,
    sample_agent: Agent,
):
    """
    Criterion 5.3: Concurrent competing assignments cannot both succeed.
    20 parallel tasks simultaneously attempt to insert an active call bound to the same agent.
    Guaranteed by the Partial Unique Index and SQLite concurrency locking:
    Exactly 1 transaction commits successfully; the other 19 are rejected with IntegrityError
    (unique constraint violation) or lock contention, proving concurrent competing assignments
    cannot both succeed.
    """
    total_competitors = 20
    barrier = asyncio.Event()

    async def competitor_task(task_idx: int) -> bool:
        await barrier.wait()  # Align start time for maximum contention
        try:
            async with session_factory() as session:
                call = CallRecord(
                    campaign_id=sample_campaign.id,
                    borrower_id=sample_borrower.id,
                    agent_id=sample_agent.id,
                    status=CallStatus.RINGING.value,
                    idempotency_key=f"competing_call_{task_idx}",
                )
                session.add(call)
                await session.commit()
                return True
        except (IntegrityError, OperationalError):
            return False

    tasks = [asyncio.create_task(competitor_task(i)) for i in range(total_competitors)]
    barrier.set()  # Release all tasks simultaneously
    results = await asyncio.gather(*tasks)

    successes = [r for r in results if r is True]
    failures = [r for r in results if r is False]

    # Exactly 1 winner, exactly 19 rejected
    assert len(successes) == 1, f"Expected 1 winner, got {len(successes)}"
    assert len(failures) == total_competitors - 1, f"Expected {total_competitors - 1} failures, got {len(failures)}"


@pytest.mark.asyncio
async def test_concurrent_competing_bridge_claims_single_winner(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_borrower: Borrower,
):
    """
    Multiple concurrent worker tasks simultaneously attempt to execute the bridge claim
    for the same ringing call and agent.
    Exactly 1 worker successfully claims the bridge; all other workers fail or receive ALREADY_CLAIMED_OR_TERMINAL.
    """
    claim_service = AtomicBridgeClaimService(session_factory)
    now = datetime.now(timezone.utc)

    async with session_factory() as session:
        agent = Agent(
            campaign_id=sample_campaign.id,
            name="Contested Agent",
            status=AgentStatus.DIALING.value,
            last_heartbeat_at=now,
        )
        session.add(agent)
        await session.commit()
        await session.refresh(agent)
        agent_id = agent.id

        call = CallRecord(
            campaign_id=sample_campaign.id,
            borrower_id=sample_borrower.id,
            agent_id=agent_id,
            status=CallStatus.ANSWERED.value,
            idempotency_key="call_contested_bridge",
        )
        session.add(call)
        await session.commit()
        await session.refresh(call)
        call_id = call.id

        agent.current_call_id = call_id
        await session.commit()

    total_workers = 10
    barrier = asyncio.Event()

    async def worker_claim(worker_idx: int):
        await barrier.wait()
        return await claim_service.execute_bridge_claim(
            call_id=call_id,
            agent_id=agent_id,
            now=now,
        )

    tasks = [asyncio.create_task(worker_claim(i)) for i in range(total_workers)]
    barrier.set()
    results = await asyncio.gather(*tasks)

    claimed_results = [r for r in results if r.status == "CLAIM_SUCCEEDED"]
    non_claimed_results = [r for r in results if r.status != "CLAIM_SUCCEEDED"]

    assert len(claimed_results) == 1, f"Expected 1 claim winner, got {len(claimed_results)}"
    assert len(non_claimed_results) == total_workers - 1
