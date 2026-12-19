"""Unit tests for SQLAlchemy 2.0 domain models."""
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smartdialer.domain.models import (
    Campaign,
    Agent,
    Borrower,
    CallRecord,
    OutboxEvent,
    ProviderEventRecord,
    SafetyDecisionRecord,
    PacingDecisionRecord,
)
from smartdialer.domain.enums import AgentStatus, CallStatus, DialingMode, CampaignStatus


@pytest.mark.asyncio
async def test_campaign_creation_and_relationships(db_session: AsyncSession):
    campaign = Campaign(
        name="Auto Loan Recovery",
        status=CampaignStatus.ACTIVE.value,
        dialing_mode=DialingMode.PREDICTIVE.value,
        max_concurrent_calls=25,
        target_abandonment_rate=0.03,
    )
    db_session.add(campaign)
    await db_session.commit()
    await db_session.refresh(campaign)

    assert campaign.id is not None
    assert campaign.version == 1
    assert campaign.name == "Auto Loan Recovery"
    assert campaign.dialing_mode == DialingMode.PREDICTIVE.value


@pytest.mark.asyncio
async def test_agent_creation_and_heartbeat_helper(db_session: AsyncSession, sample_campaign: Campaign):
    agent = Agent(
        campaign_id=sample_campaign.id,
        name="Agent 007",
        status=AgentStatus.AVAILABLE.value,
    )
    db_session.add(agent)
    await db_session.commit()
    await db_session.refresh(agent)

    # Missing heartbeat is considered stale
    assert agent.is_heartbeat_stale() is True


@pytest.mark.asyncio
async def test_call_record_attributes_and_relationships(
    db_session: AsyncSession,
    sample_campaign: Campaign,
    sample_borrower: Borrower,
    sample_agent: Agent,
):
    call = CallRecord(
        campaign_id=sample_campaign.id,
        borrower_id=sample_borrower.id,
        agent_id=sample_agent.id,
        status=CallStatus.QUEUED.value,
        idempotency_key="call_test_12345",
    )
    db_session.add(call)
    await db_session.commit()
    await db_session.refresh(call)

    assert call.id is not None
    assert call.status == CallStatus.QUEUED.value
    assert call.version == 1
    assert call.idempotency_key == "call_test_12345"


@pytest.mark.asyncio
async def test_events_and_decisions_persistence(
    db_session: AsyncSession,
    sample_campaign: Campaign,
):
    outbox = OutboxEvent(
        aggregate_type="CALL",
        aggregate_id="101",
        event_type="PLACE_CALL",
        payload='{"phone": "+15551234567"}',
    )
    provider_event = ProviderEventRecord(
        provider_event_id="evt_ext_999",
        event_type="ANSWERED",
    )
    safety_decision = SafetyDecisionRecord(
        campaign_id=sample_campaign.id,
        requested_calls=5,
        approved_calls=5,
        decision="APPROVE",
        reason="Normal operating band",
        available_agents=5,
        ringing_calls=0,
    )
    pacing_decision = PacingDecisionRecord(
        campaign_id=sample_campaign.id,
        proposed_calls=5,
        available_agents=5,
        active_calls=0,
        ewma_answer_rate=0.5,
        ewma_talk_time=90.0,
    )

    db_session.add_all([outbox, provider_event, safety_decision, pacing_decision])
    await db_session.commit()

    assert outbox.id is not None
    assert provider_event.id is not None
    assert safety_decision.id is not None
    assert pacing_decision.id is not None
