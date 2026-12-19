"""Pytest fixtures for SmartDialer testing."""
import asyncio
import os
import sys
import tempfile
from datetime import datetime, timezone
import pytest
import pytest_asyncio
from sqlalchemy import text, event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

# Ensure src is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from smartdialer.domain.models.base import Base
from smartdialer.domain.models.campaign import Campaign
from smartdialer.domain.models.agent import Agent
from smartdialer.domain.models.borrower import Borrower
from smartdialer.domain.models.call import CallRecord
from smartdialer.domain.enums import AgentStatus, CallStatus, DialingMode, CampaignStatus, BorrowerStatus


@pytest.fixture(scope="session")
def event_loop():
    """Create an instance of the default event loop for each test case."""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest_asyncio.fixture
async def async_engine():
    """
    Isolated temporary SQLite engine configured with WAL journal mode,
    NullPool, and busy timeout to accurately test concurrent async operations.
    """
    temp_dir = tempfile.mkdtemp()
    db_file = os.path.join(temp_dir, "test_smartdialer.db")
    db_url = f"sqlite+aiosqlite:///{db_file}"

    engine = create_async_engine(
        db_url,
        connect_args={"timeout": 30.0},
        poolclass=NullPool,
    )

    @event.listens_for(engine.sync_engine, "connect")
    def setup_pragmas(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
        cursor.execute("PRAGMA foreign_keys=ON;")
        cursor.execute("PRAGMA busy_timeout=30000;")
        cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    yield engine

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()

    # Clean up temp files
    try:
        if os.path.exists(db_file):
            os.remove(db_file)
        # WAL / SHM files
        wal = db_file + "-wal"
        shm = db_file + "-shm"
        if os.path.exists(wal):
            os.remove(wal)
        if os.path.exists(shm):
            os.remove(shm)
        os.rmdir(temp_dir)
    except Exception:
        pass


@pytest_asyncio.fixture
async def session_factory(async_engine):
    """Async sessionmaker bound to test engine."""
    return async_sessionmaker(
        bind=async_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )


@pytest_asyncio.fixture
async def db_session(session_factory):
    """Provides a transactional AsyncSession for unit tests."""
    async with session_factory() as session:
        yield session


@pytest_asyncio.fixture
async def sample_campaign(db_session: AsyncSession) -> Campaign:
    """Pre-seeded Campaign for testing."""
    campaign = Campaign(
        name="Test Collections Campaign",
        status=CampaignStatus.ACTIVE.value,
        dialing_mode=DialingMode.PROGRESSIVE.value,
        max_concurrent_calls=10,
        target_abandonment_rate=0.03,
        max_attempts_per_borrower=3,
        cooldown_period_seconds=3600,
    )
    db_session.add(campaign)
    await db_session.commit()
    await db_session.refresh(campaign)
    return campaign


@pytest_asyncio.fixture
async def sample_agent(db_session: AsyncSession, sample_campaign: Campaign) -> Agent:
    """Pre-seeded Agent with fresh heartbeat."""
    agent = Agent(
        campaign_id=sample_campaign.id,
        name="Alice Agent",
        status=AgentStatus.AVAILABLE.value,
        last_heartbeat_at=datetime.now(timezone.utc),
    )
    db_session.add(agent)
    await db_session.commit()
    await db_session.refresh(agent)
    return agent


@pytest_asyncio.fixture
async def sample_borrower(db_session: AsyncSession, sample_campaign: Campaign) -> Borrower:
    """Pre-seeded Borrower lead."""
    borrower = Borrower(
        campaign_id=sample_campaign.id,
        name="Bob Borrower",
        phone_number="+15551234567",
        status=BorrowerStatus.PENDING.value,
    )
    db_session.add(borrower)
    await db_session.commit()
    await db_session.refresh(borrower)
    return borrower
