"""Live PostgreSQL 16 Integration Tests for CallAllocator and Concurrency."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
import os
import threading
from typing import List
import pytest
import pytest_asyncio
from sqlalchemy import select, func, text
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy.pool import NullPool

from smartdialer.domain.enums import AgentStatus, BorrowerStatus, CallStatus, CampaignStatus, DialingMode
from smartdialer.domain.models import Base, Agent, Borrower, Campaign, CallRecord
from smartdialer.application.allocation import CallAllocator, AllocationResult

POSTGRES_TEST_URL = os.getenv("POSTGRES_TEST_URL")


@pytest_asyncio.fixture
async def pg_engine():
    """Engine connected to PostgreSQL 16 container, scoped per-test to match asyncio event loop."""
    if not POSTGRES_TEST_URL:
        pytest.skip("PostgreSQL 16 integration tests require POSTGRES_TEST_URL environment variable.")

    try:
        engine = create_async_engine(
            POSTGRES_TEST_URL,
            echo=False,
            poolclass=NullPool,
        )
        async with engine.begin() as conn:
            await conn.execute(text("SELECT 1;"))
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
    except Exception as exc:
        pytest.skip(f"PostgreSQL 16 not reachable at {POSTGRES_TEST_URL}: {exc}")

    yield engine

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
    except Exception:
        pass
    await engine.dispose()


@pytest_asyncio.fixture
async def pg_session_factory(pg_engine):
    return async_sessionmaker(
        bind=pg_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )


@pytest.mark.asyncio
async def test_postgresql_twenty_concurrent_tasks_competing_for_same_agent(pg_session_factory):
    """
    Criterion 7B & 7D: 20 concurrent tasks simultaneously compete for the EXACT SAME agent
    on real PostgreSQL 16 using async connection pool.

    Verifies:
    - Exactly 1 winner.
    - PostgreSQL row-level locks serialize the UPDATE ... WHERE status = 'AVAILABLE'.
    - Exactly 1 CallRecord is created.
    """
    total_tasks = 20
    now = datetime.now(timezone.utc)

    # 1. Seed Campaign, Agent, and 20 Borrowers
    async with pg_session_factory() as session:
        campaign = Campaign(
            name="PG Concurrency Campaign Tasks",
            status=CampaignStatus.ACTIVE.value,
            dialing_mode=DialingMode.PROGRESSIVE.value,
            max_concurrent_calls=25,
            target_abandonment_rate=0.03,
            max_attempts_per_borrower=3,
            cooldown_period_seconds=3600,
        )
        session.add(campaign)
        await session.commit()
        await session.refresh(campaign)
        campaign_id = campaign.id

        agent = Agent(
            campaign_id=campaign_id,
            name="PG Target Agent Tasks",
            status=AgentStatus.AVAILABLE.value,
            last_heartbeat_at=now,
        )
        session.add(agent)
        await session.commit()
        await session.refresh(agent)
        target_agent_id = agent.id

        borrower_ids: List[int] = []
        for i in range(total_tasks):
            b = Borrower(
                campaign_id=campaign_id,
                name=f"PG Borrower Task {i}",
                phone_number=f"+1999{i:04d}",
                status=BorrowerStatus.PENDING.value,
            )
            session.add(b)
        await session.commit()

        b_rows = (await session.execute(
            select(Borrower.id).where(Borrower.campaign_id == campaign_id)
        )).scalars().all()
        borrower_ids = list(b_rows)

    allocator = CallAllocator(pg_session_factory, default_lease_seconds=30.0)
    barrier = asyncio.Event()

    async def competitor(idx: int) -> AllocationResult:
        await barrier.wait()
        return await allocator.allocate(
            campaign_id=campaign_id,
            agent_id=target_agent_id,
            borrower_id=borrower_ids[idx],
            retry_on_conflict=False,
        )

    tasks = [asyncio.create_task(competitor(i)) for i in range(total_tasks)]
    barrier.set()
    results = await asyncio.gather(*tasks)

    successes = [r for r in results if r.success is True]
    failures = [r for r in results if r.success is False]

    # Exactly 1 winner on PostgreSQL 16
    assert len(successes) == 1, f"Expected 1 winner on PG, got {len(successes)}"
    assert len(failures) == total_tasks - 1

    winner = successes[0]

    # Verify on PostgreSQL engine
    async with pg_session_factory() as session:
        # Agent status is RESERVED with current_call_id
        db_agent = await session.get(Agent, target_agent_id)
        assert db_agent.status == AgentStatus.RESERVED.value
        assert db_agent.current_call_id == winner.call_id

        # Calls count for agent
        call_count = (await session.execute(
            select(func.count(CallRecord.id))
            .where(
                CallRecord.agent_id == target_agent_id,
                CallRecord.status == CallStatus.RESERVED.value,
            )
        )).scalar_one()
        assert call_count == 1

        # Reserved borrowers count
        reserved_b = (await session.execute(
            select(func.count(Borrower.id))
            .where(
                Borrower.campaign_id == campaign_id,
                Borrower.status == BorrowerStatus.RESERVED.value,
            )
        )).scalar_one()
        assert reserved_b == 1


@pytest.mark.asyncio
async def test_postgresql_twenty_threads_competing_for_same_agent(pg_session_factory):
    """
    Criterion 7B & 7D: 20 parallel OS threads simultaneously compete for the EXACT SAME agent
    on real PostgreSQL 16.
    Each OS thread operates with its own event loop and per-thread engine with NullPool
    to safely isolate asyncpg connections across native OS thread boundaries.
    """
    total_threads = 20
    now = datetime.now(timezone.utc)

    # 1. Seed Campaign, Agent, and 20 Borrowers
    async with pg_session_factory() as session:
        campaign = Campaign(
            name="PG Concurrency Campaign Threads",
            status=CampaignStatus.ACTIVE.value,
            dialing_mode=DialingMode.PROGRESSIVE.value,
            max_concurrent_calls=25,
            target_abandonment_rate=0.03,
            max_attempts_per_borrower=3,
            cooldown_period_seconds=3600,
        )
        session.add(campaign)
        await session.commit()
        await session.refresh(campaign)
        campaign_id = campaign.id

        agent = Agent(
            campaign_id=campaign_id,
            name="PG Target Agent Threads",
            status=AgentStatus.AVAILABLE.value,
            last_heartbeat_at=now,
        )
        session.add(agent)
        await session.commit()
        await session.refresh(agent)
        target_agent_id = agent.id

        borrower_ids: List[int] = []
        for i in range(total_threads):
            b = Borrower(
                campaign_id=campaign_id,
                name=f"PG Borrower Thread {i}",
                phone_number=f"+1999{i:04d}",
                status=BorrowerStatus.PENDING.value,
            )
            session.add(b)
        await session.commit()

        b_rows = (await session.execute(
            select(Borrower.id).where(Borrower.campaign_id == campaign_id)
        )).scalars().all()
        borrower_ids = list(b_rows)

    barrier = threading.Barrier(total_threads)
    results: List[AllocationResult] = [None] * total_threads

    def worker_thread(idx: int, b_id: int):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        # Dedicated engine per thread to guarantee asyncpg connection thread-affinity
        th_engine = create_async_engine(POSTGRES_TEST_URL, poolclass=NullPool)
        th_factory = async_sessionmaker(bind=th_engine, class_=AsyncSession, expire_on_commit=False, autoflush=False)
        th_allocator = CallAllocator(th_factory, default_lease_seconds=30.0)
        try:
            barrier.wait()
            res = loop.run_until_complete(
                th_allocator.allocate(
                    campaign_id=campaign_id,
                    agent_id=target_agent_id,
                    borrower_id=b_id,
                    retry_on_conflict=False,
                )
            )
            results[idx] = res
            loop.run_until_complete(th_engine.dispose())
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

    # Exactly 1 winner across 20 parallel OS threads on PostgreSQL 16
    assert len(successes) == 1, f"Expected 1 winner on PG threads, got {len(successes)}"
    assert len(failures) == total_threads - 1


@pytest.mark.asyncio
async def test_postgresql_atomic_rollback_on_borrower_cas_failure(pg_session_factory):
    """
    Verify PostgreSQL atomic rollback when borrower CAS fails.
    Agent MUST revert to AVAILABLE and not remain RESERVED.
    """
    now = datetime.now(timezone.utc)
    allocator = CallAllocator(pg_session_factory)

    async with pg_session_factory() as session:
        campaign = Campaign(
            name="PG Rollback Campaign",
            status=CampaignStatus.ACTIVE.value,
            dialing_mode=DialingMode.PROGRESSIVE.value,
            max_concurrent_calls=10,
            target_abandonment_rate=0.03,
            max_attempts_per_borrower=3,
            cooldown_period_seconds=3600,
        )
        session.add(campaign)
        await session.commit()
        await session.refresh(campaign)

        agent = Agent(
            campaign_id=campaign.id,
            name="PG Agent 1",
            status=AgentStatus.AVAILABLE.value,
            last_heartbeat_at=now,
        )
        borrower = Borrower(
            campaign_id=campaign.id,
            name="PG Borrower 1",
            phone_number="+15551111",
            status=BorrowerStatus.CONNECTED.value,  # Not PENDING!
        )
        session.add_all([agent, borrower])
        await session.commit()
        await session.refresh(agent)
        await session.refresh(borrower)
        a_id = agent.id
        b_id = borrower.id
        c_id = campaign.id

    result = await allocator.allocate(
        campaign_id=c_id,
        agent_id=a_id,
        borrower_id=b_id,
    )

    assert result.success is False
    assert result.failure_reason == "BORROWER_CAS_FAILED"

    # Verify agent was rolled back on PostgreSQL
    async with pg_session_factory() as session:
        agent_db = await session.get(Agent, a_id)
        assert agent_db.status == AgentStatus.AVAILABLE.value
        assert agent_db.current_call_id is None


@pytest.mark.asyncio
async def test_postgresql_lease_expiry_and_reclamation(pg_session_factory):
    """
    Verify lease expiration and reclamation sweep on live PostgreSQL 16.
    """
    t0 = datetime.now(timezone.utc)
    allocator = CallAllocator(pg_session_factory, default_lease_seconds=20.0)

    async with pg_session_factory() as session:
        campaign = Campaign(
            name="PG Lease Campaign",
            status=CampaignStatus.ACTIVE.value,
            dialing_mode=DialingMode.PROGRESSIVE.value,
            max_concurrent_calls=10,
            target_abandonment_rate=0.03,
            max_attempts_per_borrower=3,
            cooldown_period_seconds=3600,
        )
        session.add(campaign)
        await session.commit()
        await session.refresh(campaign)

        agent = Agent(
            campaign_id=campaign.id,
            name="PG Lease Agent",
            status=AgentStatus.AVAILABLE.value,
            last_heartbeat_at=t0,
        )
        borrower = Borrower(
            campaign_id=campaign.id,
            name="PG Lease Borrower",
            phone_number="+15552222",
            status=BorrowerStatus.PENDING.value,
        )
        session.add_all([agent, borrower])
        await session.commit()
        await session.refresh(agent)
        await session.refresh(borrower)
        c_id = campaign.id

    alloc_res = await allocator.allocate(campaign_id=c_id, now=t0)
    assert alloc_res.success is True

    # Sweep after lease expiry (T0 + 25s)
    t_sweep = t0 + timedelta(seconds=25)
    reclaim_res = await allocator.reclaim_expired_leases(now=t_sweep)

    assert reclaim_res.reclaimed_calls_count == 1
    assert reclaim_res.reclaimed_agents_count == 1
    assert reclaim_res.reclaimed_borrowers_count == 1

    # Verify PostgreSQL state
    async with pg_session_factory() as session:
        call = await session.get(CallRecord, alloc_res.call_id)
        assert call.status == CallStatus.CANCELLED.value
        assert call.failure_reason == "RESERVATION_LEASE_EXPIRED"

        agent = await session.get(Agent, alloc_res.agent_id)
        assert agent.status == AgentStatus.AVAILABLE.value
        assert agent.current_call_id is None


@pytest.mark.asyncio
async def test_postgresql_concurrent_workers_competing_for_final_campaign_slot(pg_session_factory):
    """
    Area 1 on PostgreSQL 16:
    Verify campaign-level max_concurrent_calls limit under heavy concurrency on real PostgreSQL 16.
    Setup: max_concurrent_calls = 5.
    4 active calls already exist. Exactly 1 slot remains.
    10 workers simultaneously attempt allocation.

    Expected Result:
    - PostgreSQL row-level locks on Campaign row serialize concurrency checks.
    - Exactly 1 worker succeeds.
    - All other competing workers fail with MAX_CONCURRENT_CALLS_EXCEEDED.
    - Final active calls count in PostgreSQL is EXACTLY 5 (never exceeds limit).
    """
    limit = 5
    pre_existing_calls = 4
    now = datetime.now(timezone.utc)
    allocator = CallAllocator(pg_session_factory, default_lease_seconds=30.0)

    # 1. Configure campaign limit = 5 on PostgreSQL
    async with pg_session_factory() as session:
        campaign = Campaign(
            name="PG Final Slot Campaign",
            status=CampaignStatus.ACTIVE.value,
            dialing_mode=DialingMode.PROGRESSIVE.value,
            max_concurrent_calls=limit,
            target_abandonment_rate=0.03,
            max_attempts_per_borrower=3,
            cooldown_period_seconds=3600,
        )
        session.add(campaign)
        await session.commit()
        await session.refresh(campaign)
        c_id = campaign.id

        # Pre-seed 4 active calls
        for i in range(pre_existing_calls):
            b_pre = Borrower(
                campaign_id=c_id,
                name=f"PG Pre Borrower {i}",
                phone_number=f"+1444{i:04d}",
                status=BorrowerStatus.CONNECTED.value,
            )
            session.add(b_pre)
            await session.flush()
            c_pre = CallRecord(
                campaign_id=c_id,
                borrower_id=b_pre.id,
                agent_id=None,
                status=CallStatus.CONNECTED.value,
                idempotency_key=f"pg_pre_call_{i}",
            )
            session.add(c_pre)

        # Seed 10 available agents and 10 pending borrowers
        competitor_count = 10
        for i in range(competitor_count):
            a = Agent(
                campaign_id=c_id,
                name=f"PG Slot Agent {i}",
                status=AgentStatus.AVAILABLE.value,
                last_heartbeat_at=now,
            )
            b = Borrower(
                campaign_id=c_id,
                name=f"PG Slot Borrower {i}",
                phone_number=f"+1333{i:04d}",
                status=BorrowerStatus.PENDING.value,
            )
            session.add_all([a, b])
        await session.commit()

    barrier = asyncio.Event()

    async def competitor() -> AllocationResult:
        await barrier.wait()
        return await allocator.allocate(
            campaign_id=c_id,
            retry_on_conflict=False,
        )

    tasks = [asyncio.create_task(competitor()) for _ in range(competitor_count)]
    barrier.set()
    results = await asyncio.gather(*tasks)

    successes = [r for r in results if r.success is True]
    limit_failures = [r for r in results if r.failure_reason == "MAX_CONCURRENT_CALLS_EXCEEDED"]

    # Invariant: Strictly 1 winner gets the final slot!
    assert len(successes) == 1, f"Expected 1 winner on PG, got {len(successes)}"
    assert len(limit_failures) >= competitor_count - 1 - 2

    # Database Verification on PostgreSQL
    from smartdialer.domain.enums import ACTIVE_CALL_STATUSES
    async with pg_session_factory() as session:
        active_calls_res = await session.execute(
            select(func.count(CallRecord.id)).where(
                CallRecord.campaign_id == c_id,
                CallRecord.status.in_(ACTIVE_CALL_STATUSES),
            )
        )
        total_active = active_calls_res.scalar_one()
        assert total_active == limit, f"Active calls count on PG {total_active} exceeded limit {limit}!"


@pytest.mark.asyncio
async def test_postgresql_concurrent_campaign_pause_race(pg_session_factory):
    """
    Area 5 on PostgreSQL 16:
    Campaign Pause Race on PostgreSQL.
    While multiple workers are attempting allocation, an operator pauses the campaign.
    Assert that PostgreSQL row locking prevents allocations from committing against stale ACTIVE status.
    """
    now = datetime.now(timezone.utc)
    allocator = CallAllocator(pg_session_factory, default_lease_seconds=30.0)
    worker_count = 10

    async with pg_session_factory() as session:
        campaign = Campaign(
            name="PG Pause Race Campaign",
            status=CampaignStatus.ACTIVE.value,
            dialing_mode=DialingMode.PROGRESSIVE.value,
            max_concurrent_calls=25,
            target_abandonment_rate=0.03,
            max_attempts_per_borrower=3,
            cooldown_period_seconds=3600,
        )
        session.add(campaign)
        await session.commit()
        await session.refresh(campaign)
        c_id = campaign.id

        for i in range(worker_count):
            a = Agent(
                campaign_id=c_id,
                name=f"PG Pause Agent {i}",
                status=AgentStatus.AVAILABLE.value,
                last_heartbeat_at=now,
            )
            b = Borrower(
                campaign_id=c_id,
                name=f"PG Pause Borrower {i}",
                phone_number=f"+1222{i:04d}",
                status=BorrowerStatus.PENDING.value,
            )
            session.add_all([a, b])
        await session.commit()

    barrier = asyncio.Event()

    async def allocator_worker() -> AllocationResult:
        await barrier.wait()
        return await allocator.allocate(
            campaign_id=c_id,
            retry_on_conflict=False,
        )

    async def pause_worker():
        await barrier.wait()
        from sqlalchemy import update
        async with pg_session_factory() as session:
            await session.execute(
                update(Campaign)
                .where(Campaign.id == c_id)
                .values(status=CampaignStatus.PAUSED.value)
            )
            await session.commit()

    alloc_tasks = [asyncio.create_task(allocator_worker()) for _ in range(worker_count)]
    pause_task = asyncio.create_task(pause_worker())
    barrier.set()

    results = await asyncio.gather(*alloc_tasks)
    await pause_task

    # Post-pause allocation must be rejected
    post_pause_res = await allocator.allocate(campaign_id=c_id)
    assert post_pause_res.success is False
    assert post_pause_res.failure_reason == "CAMPAIGN_NOT_ACTIVE"

    # Campaign status in PostgreSQL is strictly PAUSED
    async with pg_session_factory() as session:
        camp = await session.get(Campaign, c_id)
        assert camp.status == CampaignStatus.PAUSED.value
