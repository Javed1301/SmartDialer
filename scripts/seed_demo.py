"""Idempotent seed script populating synthetic demo campaigns, agents, and borrowers."""
import asyncio
from datetime import datetime, timezone
import logging

from sqlalchemy import select

from smartdialer.core.config import get_settings
from smartdialer.domain.enums import AgentStatus, BorrowerStatus, CampaignStatus, DialingMode
from smartdialer.domain.models import Agent, Borrower, Campaign
from smartdialer.infrastructure.persistence.database import create_engine_for_url, create_session_factory

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


async def seed_demo() -> None:
    settings = get_settings()
    engine = create_engine_for_url(settings.database_url)
    session_factory = create_session_factory(engine)
    now = datetime.now(timezone.utc)

    async with session_factory() as session:
        # 1. Seed 2 synthetic campaigns
        campaign_specs = [
            {
                "name": "Demo Early Delinquency (Predictive)",
                "dialing_mode": DialingMode.PREDICTIVE.value,
                "max_concurrent_calls": 10,
                "target_abandonment_rate": 0.03,
                "max_attempts_per_borrower": 3,
                "cooldown_period_seconds": 300,
                "provider_name": "mock_a",
            },
            {
                "name": "Demo Reminder Outreach (Progressive)",
                "dialing_mode": DialingMode.PROGRESSIVE.value,
                "max_concurrent_calls": 5,
                "target_abandonment_rate": 0.02,
                "max_attempts_per_borrower": 3,
                "cooldown_period_seconds": 600,
                "provider_name": "mock_b",
            },
        ]

        campaigns = []
        for spec in campaign_specs:
            existing = (
                await session.execute(select(Campaign).where(Campaign.name == spec["name"]))
            ).scalar_one_or_none()
            if existing:
                campaigns.append(existing)
                continue
            camp = Campaign(status=CampaignStatus.ACTIVE.value, version=1, **spec)
            session.add(camp)
            await session.flush()
            campaigns.append(camp)
            logger.info("Created campaign id=%s name='%s'", camp.id, camp.name)

        # 2. Seed agents across realistic states (idempotent by name + campaign_id)
        agent_specs = [
            (campaigns[0].id, "Agent-01 (Demo)", AgentStatus.AVAILABLE.value),
            (campaigns[0].id, "Agent-02 (Demo)", AgentStatus.AVAILABLE.value),
            (campaigns[0].id, "Agent-03 (Demo)", AgentStatus.AVAILABLE.value),
            (campaigns[0].id, "Agent-04 (Demo)", AgentStatus.AVAILABLE.value),
            (campaigns[0].id, "Agent-05 (Demo)", AgentStatus.PAUSED.value),
            (campaigns[0].id, "Agent-06 (Demo)", AgentStatus.OFFLINE.value),
            (campaigns[1].id, "Agent-07 (Demo)", AgentStatus.AVAILABLE.value),
            (campaigns[1].id, "Agent-08 (Demo)", AgentStatus.AVAILABLE.value),
        ]
        for camp_id, name, status in agent_specs:
            existing = (
                await session.execute(
                    select(Agent).where(Agent.campaign_id == camp_id, Agent.name == name)
                )
            ).scalar_one_or_none()
            if existing:
                continue
            session.add(
                Agent(
                    name=name,
                    campaign_id=camp_id,
                    status=status,
                    last_heartbeat_at=now,
                    version=1,
                )
            )
            logger.info("Created agent name='%s' status=%s", name, status)

        # 3. Seed synthetic borrower records (clearly fictional test numbers)
        for camp_idx, camp in enumerate(campaigns):
            count = 15 if camp_idx == 0 else 8
            for i in range(1, count + 1):
                b_name = f"Synthetic Borrower {camp_idx + 1}-{i:02d}"
                phone = f"+15550{camp_idx + 1}0{i:04d}"
                existing = (
                    await session.execute(
                        select(Borrower).where(
                            Borrower.campaign_id == camp.id,
                            Borrower.phone_number == phone,
                        )
                    )
                ).scalar_one_or_none()
                if existing:
                    continue
                session.add(
                    Borrower(
                        campaign_id=camp.id,
                        name=b_name,
                        phone_number=phone,
                        status=BorrowerStatus.PENDING.value,
                        attempt_count=0,
                        version=1,
                    )
                )

        await session.commit()
        logger.info("Demo seed complete.")

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(seed_demo())
