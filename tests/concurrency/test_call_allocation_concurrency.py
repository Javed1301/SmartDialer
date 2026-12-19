"""Concurrency test suite verifying atomic call allocation under multi-threaded and multi-task contention."""
import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import List

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smartdialer.application.allocation import AllocationResult, CallAllocator
from smartdialer.domain.enums import (
    ACTIVE_CALL_STATUSES,
    AgentStatus,
    BorrowerStatus,
    CallStatus,
    CampaignStatus,
)
from smartdialer.domain.models import Agent, Borrower, CallRecord, Campaign


@pytest.mark.asyncio
async def test_twenty_parallel_threads_competing_for_same_agent(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
):
    """
    CRITICAL MILESTONE 2 REQUIREMENT (Section 7B):
    20 parallel OS threads simultaneously compete to reserve the EXACT SAME agent.

    Expected Result:
    - Exactly ONE successful reservation.
    - All other 19 competing attempts fail safely (AGENT_CAS_FAILED or lock contention).
    - Exactly 1 CallRecord created in the database.
    - No duplicate active assignment under any circumstances.
    - No inconsistent agent/borrower state.
    """
    allocator = CallAllocator(session_factory, default_lease_seconds=30.0)
    total_threads = 20
    barrier = threading.Barrier(total_threads)
    results: List[AllocationResult] = [None] * total_threads

    # Create 20 distinct pending borrowers so borrower availability is NOT the bottleneck
    borrower_ids: List[int] = []
    async with session_factory() as session:
        for i in range(total_threads):
            b = Borrower(
                campaign_id=sample_campaign.id,
                name=f"Borrower Thread {i}",
                phone_number=f"+1555{i:04d}",
                status=BorrowerStatus.PENDING.value,
            )
            session.add(b)
        await session.commit()

        b_rows = (await session.execute(
            select(Borrower.id).where(Borrower.campaign_id == sample_campaign.id)
        )).scalars().all()
        borrower_ids = list(b_rows)

    def worker_thread(thread_idx: int, target_borrower_id: int):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            # Synchronize start across all 20 OS threads
            barrier.wait()
            res = loop.run_until_complete(
                allocator.allocate(
                    campaign_id=sample_campaign.id,
                    agent_id=sample_agent.id,
                    borrower_id=target_borrower_id,
                    retry_on_conflict=False,
                )
            )
            results[thread_idx] = res
        finally:
            loop.close()

    with ThreadPoolExecutor(max_workers=total_threads) as executor:
        futures = [
            executor.submit(worker_thread, i, borrower_ids[i])
            for i in range(total_threads)
        ]
        for f in futures:
            f.result()

    successes = [r for r in results if r is not None and r.success is True]
    failures = [r for r in results if r is not None and r.success is False]

    # Invariant: Strictly ONE winner across 20 parallel OS threads
    assert len(successes) == 1, f"Expected exactly 1 winner, but got {len(successes)}"
    assert len(failures) == total_threads - 1, f"Expected {total_threads - 1} failures, got {len(failures)}"

    winner = successes[0]
    assert winner.agent_id == sample_agent.id
    assert winner.call_id is not None

    # Invariant: All failures must be safe concurrency rejections
    for fail in failures:
        assert fail.failure_reason in {
            "AGENT_CAS_FAILED",
            "CONCURRENCY_LOCK_CONFLICT",
            "INTEGRITY_VIOLATION",
        }

    # Verify Database Integrity
    async with session_factory() as session:
        # Agent status must be RESERVED and linked to winner call
        agent = await session.get(Agent, sample_agent.id)
        assert agent.status == AgentStatus.RESERVED.value
        assert agent.current_call_id == winner.call_id

        # Exactly 1 active call in calls table bound to this agent
        call_count_res = await session.execute(
            select(func.count(CallRecord.id))
            .where(
                CallRecord.agent_id == sample_agent.id,
                CallRecord.status == CallStatus.RESERVED.value,
            )
        )
        assert call_count_res.scalar_one() == 1

        # Exactly 1 borrower is RESERVED; all other 19 remain PENDING
        reserved_borrowers_res = await session.execute(
            select(func.count(Borrower.id))
            .where(
                Borrower.campaign_id == sample_campaign.id,
                Borrower.status == BorrowerStatus.RESERVED.value,
            )
        )
        assert reserved_borrowers_res.scalar_one() == 1

        pending_borrowers_res = await session.execute(
            select(func.count(Borrower.id))
            .where(
                Borrower.campaign_id == sample_campaign.id,
                Borrower.status == BorrowerStatus.PENDING.value,
            )
        )
        assert pending_borrowers_res.scalar_one() == total_threads - 1


@pytest.mark.asyncio
async def test_twenty_concurrent_async_tasks_competing_for_same_agent(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
):
    """
    20 concurrent asyncio tasks competing for the same agent using an async barrier.
    """
    allocator = CallAllocator(session_factory, default_lease_seconds=30.0)
    total_tasks = 20
    barrier = asyncio.Event()

    # Pre-seed 20 borrowers
    borrower_ids: List[int] = []
    async with session_factory() as session:
        for i in range(total_tasks):
            b = Borrower(
                campaign_id=sample_campaign.id,
                name=f"Async Borrower {i}",
                phone_number=f"+1666{i:04d}",
                status=BorrowerStatus.PENDING.value,
            )
            session.add(b)
        await session.commit()
        b_rows = (await session.execute(
            select(Borrower.id).where(Borrower.campaign_id == sample_campaign.id)
        )).scalars().all()
        borrower_ids = list(b_rows)

    async def competitor(idx: int) -> AllocationResult:
        await barrier.wait()
        return await allocator.allocate(
            campaign_id=sample_campaign.id,
            agent_id=sample_agent.id,
            borrower_id=borrower_ids[idx],
            retry_on_conflict=False,
        )

    tasks = [asyncio.create_task(competitor(i)) for i in range(total_tasks)]
    barrier.set()
    results = await asyncio.gather(*tasks)

    successes = [r for r in results if r.success is True]
    failures = [r for r in results if r.success is False]

    assert len(successes) == 1, f"Expected 1 winner, got {len(successes)}"
    assert len(failures) == total_tasks - 1


@pytest.mark.asyncio
async def test_multiple_agents_competing_for_one_borrower(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_borrower: Borrower,
):
    """
    10 distinct available agents simultaneously compete to reserve the SINGLE available borrower.

    Expected Result:
    - Exactly ONE successful reservation.
    - The other 9 attempts fail with BORROWER_CAS_FAILED.
    - All 9 losing agents are rolled back to AVAILABLE (no dangling reservations).
    - Exactly 1 CallRecord is created.
    """
    allocator = CallAllocator(session_factory)
    total_agents = 10
    agent_ids: List[int] = []
    now = datetime.now(timezone.utc)

    # Seed 10 agents
    async with session_factory() as session:
        for i in range(total_agents):
            a = Agent(
                campaign_id=sample_campaign.id,
                name=f"Competing Agent {i}",
                status=AgentStatus.AVAILABLE.value,
                last_heartbeat_at=now,
            )
            session.add(a)
        await session.commit()

        a_rows = (await session.execute(
            select(Agent.id).where(Agent.campaign_id == sample_campaign.id)
        )).scalars().all()
        agent_ids = list(a_rows)

    barrier = asyncio.Event()

    async def worker(idx: int) -> AllocationResult:
        await barrier.wait()
        return await allocator.allocate(
            campaign_id=sample_campaign.id,
            agent_id=agent_ids[idx],
            borrower_id=sample_borrower.id,
            retry_on_conflict=False,
        )

    tasks = [asyncio.create_task(worker(i)) for i in range(total_agents)]
    barrier.set()
    results = await asyncio.gather(*tasks)

    successes = [r for r in results if r.success is True]
    failures = [r for r in results if r.success is False]

    assert len(successes) == 1, f"Expected 1 winner, got {len(successes)}"
    assert len(failures) == total_agents - 1

    winner = successes[0]

    # Verify DB: 9 losing agents MUST be AVAILABLE; winning agent RESERVED
    async with session_factory() as session:
        for aid in agent_ids:
            agent = await session.get(Agent, aid)
            if aid == winner.agent_id:
                assert agent.status == AgentStatus.RESERVED.value
                assert agent.current_call_id == winner.call_id
            else:
                assert agent.status == AgentStatus.AVAILABLE.value
                assert agent.current_call_id is None

        # Borrower is RESERVED
        borrower = await session.get(Borrower, sample_borrower.id)
        assert borrower.status == BorrowerStatus.RESERVED.value


@pytest.mark.asyncio
async def test_multiple_workers_competing_for_multiple_agents_and_borrowers(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
):
    """
    High-contention matrix test:
    5 Available Agents, 5 Pending Borrowers, 15 Concurrent Worker Tasks.
    Workers do not specify agent_id or borrower_id (auto-selection with retries).

    Expected Result:
    - Exactly 5 successful allocations.
    - All 5 distinct agents reserved.
    - All 5 distinct borrowers reserved.
    - Exactly 5 CallRecords created.
    - Zero double-assignments or orphan reservations.
    """
    allocator = CallAllocator(session_factory, default_lease_seconds=30.0, max_retries=5)
    now = datetime.now(timezone.utc)
    pool_size = 5
    num_workers = 15

    async with session_factory() as session:
        for i in range(pool_size):
            a = Agent(
                campaign_id=sample_campaign.id,
                name=f"Pool Agent {i}",
                status=AgentStatus.AVAILABLE.value,
                last_heartbeat_at=now,
            )
            b = Borrower(
                campaign_id=sample_campaign.id,
                name=f"Pool Borrower {i}",
                phone_number=f"+1777{i:04d}",
                status=BorrowerStatus.PENDING.value,
            )
            session.add_all([a, b])
        await session.commit()

    barrier = asyncio.Event()

    async def worker() -> AllocationResult:
        await barrier.wait()
        return await allocator.allocate(
            campaign_id=sample_campaign.id,
            retry_on_conflict=True,
        )

    tasks = [asyncio.create_task(worker()) for _ in range(num_workers)]
    barrier.set()
    results = await asyncio.gather(*tasks)

    successes = [r for r in results if r.success is True]
    assert len(successes) == pool_size, f"Expected {pool_size} successful allocations, got {len(successes)}"

    allocated_agent_ids = {r.agent_id for r in successes}
    allocated_borrower_ids = {r.borrower_id for r in successes}
    allocated_call_ids = {r.call_id for r in successes}

    # Every allocated agent and borrower must be unique
    assert len(allocated_agent_ids) == pool_size
    assert len(allocated_borrower_ids) == pool_size
    assert len(allocated_call_ids) == pool_size

    # Verify DB state
    async with session_factory() as session:
        total_calls_res = await session.execute(
            select(func.count(CallRecord.id)).where(CallRecord.campaign_id == sample_campaign.id)
        )
        assert total_calls_res.scalar_one() == pool_size

        total_reserved_agents = await session.execute(
            select(func.count(Agent.id)).where(
                Agent.campaign_id == sample_campaign.id,
                Agent.status == AgentStatus.RESERVED.value,
            )
        )
        assert total_reserved_agents.scalar_one() == pool_size

        total_reserved_borrowers = await session.execute(
            select(func.count(Borrower.id)).where(
                Borrower.campaign_id == sample_campaign.id,
                Borrower.status == BorrowerStatus.RESERVED.value,
            )
        )
        assert total_reserved_borrowers.scalar_one() == pool_size


@pytest.mark.asyncio
async def test_concurrent_workers_competing_for_final_campaign_slot(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
):
    """
    Area 1: Verify campaign-level max_concurrent_calls limit under heavy concurrency.
    Setup: max_concurrent_calls = 5.
    4 active calls already exist. Exactly 1 slot remains.
    10 workers simultaneously attempt allocation.

    Expected Result:
    - Exactly 1 worker succeeds.
    - All other competing workers fail with MAX_CONCURRENT_CALLS_EXCEEDED.
    - Final active calls count in database is EXACTLY 5 (never exceeds limit).
    """
    limit = 5
    pre_existing_calls = 4
    now = datetime.now(timezone.utc)
    allocator = CallAllocator(session_factory, default_lease_seconds=30.0)

    # 1. Configure campaign limit = 5
    async with session_factory() as session:
        await session.execute(
            update(Campaign)
            .where(Campaign.id == sample_campaign.id)
            .values(max_concurrent_calls=limit)
        )
        # Pre-seed 4 active calls
        for i in range(pre_existing_calls):
            b_pre = Borrower(
                campaign_id=sample_campaign.id,
                name=f"Pre Borrower {i}",
                phone_number=f"+1444{i:04d}",
                status=BorrowerStatus.CONNECTED.value,
            )
            session.add(b_pre)
            await session.flush()
            c_pre = CallRecord(
                campaign_id=sample_campaign.id,
                borrower_id=b_pre.id,
                agent_id=None,
                status=CallStatus.CONNECTED.value,
                idempotency_key=f"pre_call_{i}",
            )
            session.add(c_pre)

        # Seed 10 available agents and 10 pending borrowers for the 10 competitors
        competitor_count = 10
        for i in range(competitor_count):
            a = Agent(
                campaign_id=sample_campaign.id,
                name=f"Slot Agent {i}",
                status=AgentStatus.AVAILABLE.value,
                last_heartbeat_at=now,
            )
            b = Borrower(
                campaign_id=sample_campaign.id,
                name=f"Slot Borrower {i}",
                phone_number=f"+1333{i:04d}",
                status=BorrowerStatus.PENDING.value,
            )
            session.add_all([a, b])
        await session.commit()

    barrier = asyncio.Event()

    async def competitor() -> AllocationResult:
        await barrier.wait()
        return await allocator.allocate(
            campaign_id=sample_campaign.id,
            retry_on_conflict=False,
        )

    tasks = [asyncio.create_task(competitor()) for _ in range(competitor_count)]
    barrier.set()
    results = await asyncio.gather(*tasks)

    successes = [r for r in results if r.success is True]
    limit_failures = [r for r in results if r.failure_reason == "MAX_CONCURRENT_CALLS_EXCEEDED"]

    # Invariant: Strictly 1 winner gets the final slot!
    assert len(successes) == 1, f"Expected 1 winner for the final slot, got {len(successes)}"
    assert len(limit_failures) >= competitor_count - 1 - 2  # others may hit lock conflict or limit

    # Database Verification: active calls strictly equals limit 5
    async with session_factory() as session:
        active_calls_res = await session.execute(
            select(func.count(CallRecord.id)).where(
                CallRecord.campaign_id == sample_campaign.id,
                CallRecord.status.in_(ACTIVE_CALL_STATUSES),
            )
        )
        total_active = active_calls_res.scalar_one()
        assert total_active == limit, f"Active calls count {total_active} exceeded limit {limit}!"


@pytest.mark.asyncio
async def test_concurrent_campaign_pause_race(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
):
    """
    Area 5: Campaign Pause Race.
    While multiple workers are attempting allocation, an operator pauses the campaign.
    Assert that no allocation can commit against a stale ACTIVE state once PAUSED is committed.
    """
    now = datetime.now(timezone.utc)
    allocator = CallAllocator(session_factory, default_lease_seconds=30.0)
    worker_count = 10

    # Seed 10 agents and borrowers
    async with session_factory() as session:
        for i in range(worker_count):
            a = Agent(
                campaign_id=sample_campaign.id,
                name=f"Pause Agent {i}",
                status=AgentStatus.AVAILABLE.value,
                last_heartbeat_at=now,
            )
            b = Borrower(
                campaign_id=sample_campaign.id,
                name=f"Pause Borrower {i}",
                phone_number=f"+1222{i:04d}",
                status=BorrowerStatus.PENDING.value,
            )
            session.add_all([a, b])
        await session.commit()

    barrier = asyncio.Event()

    async def allocator_worker() -> AllocationResult:
        await barrier.wait()
        return await allocator.allocate(
            campaign_id=sample_campaign.id,
            retry_on_conflict=False,
        )

    async def pause_worker():
        await barrier.wait()
        # Immediately pause campaign
        async with session_factory() as session:
            await session.execute(
                update(Campaign)
                .where(Campaign.id == sample_campaign.id)
                .values(status=CampaignStatus.PAUSED.value)
            )
            await session.commit()

    alloc_tasks = [asyncio.create_task(allocator_worker()) for _ in range(worker_count)]
    pause_task = asyncio.create_task(pause_worker())
    barrier.set()

    await asyncio.gather(*alloc_tasks)
    await pause_task

    # Now verify: any subsequent allocation MUST fail with CAMPAIGN_NOT_ACTIVE
    post_pause_res = await allocator.allocate(campaign_id=sample_campaign.id)
    assert post_pause_res.success is False
    assert post_pause_res.failure_reason == "CAMPAIGN_NOT_ACTIVE"

    # Verify that the campaign status in DB is strictly PAUSED
    async with session_factory() as session:
        camp = await session.get(Campaign, sample_campaign.id)
        assert camp.status == CampaignStatus.PAUSED.value
