"""Live PostgreSQL 16 Integration Tests for Pacing and Safety Decision Persistence."""
import asyncio
from datetime import datetime, timezone, timedelta
import os
import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy.pool import NullPool

from smartdialer.domain.enums import AgentStatus, CallStatus, CampaignStatus, DialingMode, SafetyDecisionType
from smartdialer.domain.models import Base, Agent, Borrower, Campaign, CallRecord, SafetyDecisionRecord, PacingDecisionRecord
from smartdialer.application.pacing.engine import PredictivePacingEngine
from smartdialer.application.pacing.models import PacingTelemetry
from smartdialer.application.safety.controller import SafetyController
from smartdialer.infrastructure.recovery.circuit_breaker import CircuitBreakerRegistry

POSTGRES_TEST_URL = os.getenv("POSTGRES_TEST_URL")


@pytest_asyncio.fixture
async def pg_engine():
    """Engine connected to PostgreSQL 16 container."""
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


@pytest.mark.asyncio
async def test_pg_safety_controller_evaluates_from_live_database(pg_engine):
    """
    Verify SafetyController queries PostgreSQL 16 live tables, ignores stale heartbeats,
    evaluates decisions, and persists SafetyDecisionRecord and PacingDecisionRecord.
    """
    session_factory = async_sessionmaker(pg_engine, class_=AsyncSession, expire_on_commit=False)
    now = datetime.now(timezone.utc)

    # 1. Seed Campaign, 3 Fresh Agents, 2 Stale Agents, 1 Ringing Call
    async with session_factory() as session:
        campaign = Campaign(
            name="PG_Safety_Campaign",
            status=CampaignStatus.ACTIVE.value,
            dialing_mode=DialingMode.PREDICTIVE.value,
            max_concurrent_calls=20,
            provider_name="mock_a",
        )
        session.add(campaign)
        await session.flush()

        # 3 Fresh Available Agents (heartbeat 5 seconds ago)
        for i in range(3):
            session.add(Agent(
                campaign_id=campaign.id,
                name=f"FreshAgent_{i}",
                status=AgentStatus.AVAILABLE.value,
                last_heartbeat_at=now - timedelta(seconds=5),
            ))

        # 2 Stale Available Agents (heartbeat 60 seconds ago > 45s threshold)
        for i in range(2):
            session.add(Agent(
                campaign_id=campaign.id,
                name=f"StaleAgent_{i}",
                status=AgentStatus.AVAILABLE.value,
                last_heartbeat_at=now - timedelta(seconds=60),
            ))

        # 1 Connected Agent
        session.add(Agent(
            campaign_id=campaign.id,
            name="ConnectedAgent_1",
            status=AgentStatus.CONNECTED.value,
            last_heartbeat_at=now - timedelta(seconds=2),
        ))

        # 1 Ringing Call
        borrower = Borrower(
            campaign_id=campaign.id,
            name="John Doe",
            phone_number="+15550001",
        )
        session.add(borrower)
        await session.flush()

        session.add(CallRecord(
            campaign_id=campaign.id,
            borrower_id=borrower.id,
            status=CallStatus.RINGING.value,
            idempotency_key="key_ring_001",
        ))

        await session.commit()
        campaign_id = campaign.id

    # 2. Run Pacing Proposal and Safety Evaluation
    pacing_engine = PredictivePacingEngine()
    safety_controller = SafetyController()

    async with session_factory() as session:
        # Load campaign
        camp = await session.get(Campaign, campaign_id)
        assert camp is not None

        # Build authoritative state
        auth_state = await safety_controller.build_authoritative_state(
            session=session,
            campaign=camp,
            baseline_available=3,
        )

        # Invariant check: only 3 fresh agents counted; 2 stale agents excluded
        assert auth_state.available_agents == 3
        assert auth_state.stale_heartbeat_agents == 2
        assert auth_state.connected_agents == 1
        assert auth_state.ringing_calls == 1

        # Calculate pacing proposal
        telemetry = PacingTelemetry(
            campaign_id=campaign_id,
            available_agents=auth_state.available_agents,
            connected_agents=auth_state.connected_agents,
            ringing_calls=auth_state.ringing_calls,
            ewma_answer_rate=0.20,
            ewma_talk_time_sec=120.0,
            campaign_max_concurrent=camp.max_concurrent_calls,
        )
        proposal = pacing_engine.calculate_proposal(telemetry)

        # Persist pacing proposal
        pacing_record = await pacing_engine.persist_pacing_decision(session, proposal)
        assert pacing_record.id is not None
        assert pacing_record.proposed_calls == proposal.proposed_calls

        # Evaluate safety decision
        safety_result = safety_controller.evaluate(proposal, auth_state)
        assert safety_result.is_authorized
        assert safety_result.approved_calls > 0
        assert safety_result.decision in (SafetyDecisionType.APPROVE, SafetyDecisionType.REDUCE)

        # Persist safety decision
        safety_record = await safety_controller.persist_safety_decision(session, safety_result)
        assert safety_record.id is not None
        assert safety_record.decision == safety_result.decision.value
        await session.commit()

    # 3. Verify Persistence in PostgreSQL 16
    async with session_factory() as session:
        stmt_pacing = select(PacingDecisionRecord).where(PacingDecisionRecord.campaign_id == campaign_id)
        res_p = await session.execute(stmt_pacing)
        p_records = res_p.scalars().all()
        assert len(p_records) == 1
        assert p_records[0].proposed_calls == proposal.proposed_calls

        stmt_safety = select(SafetyDecisionRecord).where(SafetyDecisionRecord.campaign_id == campaign_id)
        res_s = await session.execute(stmt_safety)
        s_records = res_s.scalars().all()
        assert len(s_records) == 1
        assert s_records[0].decision == safety_result.decision.value
        assert s_records[0].available_agents == 3
