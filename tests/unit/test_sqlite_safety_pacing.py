"""Unit tests verifying SQLite WAL persistence of Pacing and Safety Decision Records."""
import pytest
from datetime import datetime, timezone, timedelta
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy.pool import StaticPool

from smartdialer.domain.models import Base, Agent, Borrower, Campaign, CallRecord, SafetyDecisionRecord, PacingDecisionRecord
from smartdialer.domain.enums import AgentStatus, CallStatus, CampaignStatus, DialingMode, SafetyDecisionType
from smartdialer.application.pacing.engine import PredictivePacingEngine
from smartdialer.application.pacing.models import PacingTelemetry
from smartdialer.application.safety.controller import SafetyController


@pytest.mark.asyncio
async def test_sqlite_safety_controller_evaluates_and_persists():
    """Verify end-to-end evaluation and persistence on SQLite WAL."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    now = datetime.now(timezone.utc)

    async with session_factory() as session:
        campaign = Campaign(
            name="SQLite_Safety_Camp",
            status=CampaignStatus.ACTIVE.value,
            dialing_mode=DialingMode.PREDICTIVE.value,
            max_concurrent_calls=25,
            provider_name="mock_a",
        )
        session.add(campaign)
        await session.flush()

        # 4 Available Agents (heartbeat fresh)
        for i in range(4):
            session.add(Agent(
                campaign_id=campaign.id,
                name=f"Agent_{i}",
                status=AgentStatus.AVAILABLE.value,
                last_heartbeat_at=now - timedelta(seconds=10),
            ))

        # 1 Stale Agent (heartbeat 50s ago)
        session.add(Agent(
            campaign_id=campaign.id,
            name="StaleAgent",
            status=AgentStatus.AVAILABLE.value,
            last_heartbeat_at=now - timedelta(seconds=50),
        ))

        await session.commit()
        campaign_id = campaign.id

    pacing_engine = PredictivePacingEngine()
    safety_controller = SafetyController()

    async with session_factory() as session:
        camp = await session.get(Campaign, campaign_id)
        auth_state = await safety_controller.build_authoritative_state(
            session=session,
            campaign=camp,
            baseline_available=4,
        )

        assert auth_state.available_agents == 4
        assert auth_state.stale_heartbeat_agents == 1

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
        await pacing_engine.persist_pacing_decision(session, proposal)

        result = safety_controller.evaluate(proposal, auth_state)
        assert result.is_authorized
        await safety_controller.persist_safety_decision(session, result)
        await session.commit()

    async with session_factory() as session:
        res_p = await session.execute(select(PacingDecisionRecord).where(PacingDecisionRecord.campaign_id == campaign_id))
        p_records = res_p.scalars().all()
        assert len(p_records) == 1

        res_s = await session.execute(select(SafetyDecisionRecord).where(SafetyDecisionRecord.campaign_id == campaign_id))
        s_records = res_s.scalars().all()
        assert len(s_records) == 1
        assert s_records[0].available_agents == 4

    await engine.dispose()
