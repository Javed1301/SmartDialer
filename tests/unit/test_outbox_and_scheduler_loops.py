"""Unit tests for OutboxDispatcherService daemon loop and CampaignSchedulerService."""
import asyncio
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from smartdialer.application.allocation.allocator import CallAllocator
from smartdialer.application.pacing.engine import PredictivePacingEngine
from smartdialer.application.safety.controller import SafetyController
from smartdialer.domain.enums import AgentStatus, BorrowerStatus, CampaignStatus, DialingMode, OutboxStatus
from smartdialer.domain.models import Agent, Borrower, Campaign, CallRecord, OutboxEvent
from smartdialer.infrastructure.providers.mock_provider_a import MockProviderA
from smartdialer.infrastructure.providers.registry import TelecomProviderRegistry
from smartdialer.infrastructure.workers.campaign_scheduler import CampaignSchedulerService
from smartdialer.infrastructure.workers.outbox_dispatcher import OutboxDispatcherService


@pytest.mark.asyncio
async def test_outbox_dispatcher_start_stop_drains_event(session_factory):
    now = datetime.now(timezone.utc)
    registry = TelecomProviderRegistry()
    provider = MockProviderA(name="mock_a", latency_seconds=0.0)
    registry.register(provider, set_as_default=True)

    allocator = CallAllocator(session_factory)
    async with session_factory() as session:
        camp = Campaign(
            name="Loop Camp",
            status=CampaignStatus.ACTIVE.value,
            dialing_mode=DialingMode.PROGRESSIVE.value,
            max_concurrent_calls=5,
            target_abandonment_rate=0.03,
            provider_name="mock_a",
            version=1,
        )
        session.add(camp)
        await session.flush()
        session.add(
            Agent(name="A1", campaign_id=camp.id, status=AgentStatus.AVAILABLE.value, last_heartbeat_at=now, version=1)
        )
        session.add(
            Borrower(
                campaign_id=camp.id,
                name="Test B1",
                phone_number="+15550001111",
                status=BorrowerStatus.PENDING.value,
                attempt_count=0,
                version=1,
            )
        )
        await session.commit()
        camp_id = camp.id

    allocs = await allocator.allocate_batch(campaign_id=camp_id, count=1, now=now)
    assert len(allocs) == 1 and allocs[0].success

    dispatcher = OutboxDispatcherService(session_factory=session_factory, provider_registry=registry)
    await dispatcher.start(interval_seconds=0.05)
    assert dispatcher.is_running is True

    try:
        # Give background loop time to claim and dispatch
        for _ in range(40):
            async with session_factory() as session:
                evt = (await session.execute(select(OutboxEvent))).scalar_one()
                if evt.status == OutboxStatus.PUBLISHED.value:
                    break
            await asyncio.sleep(0.05)
    finally:
        await dispatcher.stop()
        assert dispatcher.is_running is False

    async with session_factory() as session:
        evt = (await session.execute(select(OutboxEvent))).scalar_one()
        assert evt.status == OutboxStatus.PUBLISHED.value


@pytest.mark.asyncio
async def test_campaign_scheduler_respects_safety_controller_and_paused_campaigns(session_factory):
    now = datetime.now(timezone.utc)
    async with session_factory() as session:
        active = Campaign(
            name="Sched Active",
            status=CampaignStatus.ACTIVE.value,
            dialing_mode=DialingMode.PROGRESSIVE.value,
            max_concurrent_calls=5,
            target_abandonment_rate=0.03,
            provider_name="mock_a",
            version=1,
        )
        paused = Campaign(
            name="Sched Paused",
            status=CampaignStatus.PAUSED.value,
            dialing_mode=DialingMode.PROGRESSIVE.value,
            max_concurrent_calls=5,
            target_abandonment_rate=0.03,
            provider_name="mock_a",
            version=1,
        )
        session.add_all([active, paused])
        await session.flush()
        session.add(
            Agent(name="A1", campaign_id=active.id, status=AgentStatus.AVAILABLE.value, last_heartbeat_at=now, version=1)
        )
        session.add(
            Agent(name="A2", campaign_id=paused.id, status=AgentStatus.AVAILABLE.value, last_heartbeat_at=now, version=1)
        )
        session.add(
            Borrower(campaign_id=active.id, name="B1", phone_number="+15550002222", status=BorrowerStatus.PENDING.value, version=1)
        )
        session.add(
            Borrower(campaign_id=paused.id, name="B2", phone_number="+15550003333", status=BorrowerStatus.PENDING.value, version=1)
        )
        await session.commit()
        active_id, paused_id = active.id, paused.id

    scheduler = CampaignSchedulerService(
        session_factory=session_factory,
        pacing_engine=PredictivePacingEngine(),
        safety_controller=SafetyController(),
        call_allocator=CallAllocator(session_factory),
    )
    processed = await scheduler.run_tick(now=now)
    assert active_id in processed
    assert paused_id not in processed

    async with session_factory() as session:
        calls = list((await session.execute(select(CallRecord))).scalars().all())
        assert len(calls) == 1
        assert calls[0].campaign_id == active_id
