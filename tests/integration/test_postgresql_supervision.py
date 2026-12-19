"""PostgreSQL 16 integration tests for Milestone 6 supervisory persistence and telemetry."""
import asyncio
from datetime import datetime, timezone, timedelta
import os
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession

from smartdialer.domain.models import Base, Campaign, Agent, Borrower, CallRecord, SafetyDecisionRecord
from smartdialer.domain.models.supervision import SupervisoryAlertRecord
from smartdialer.application.supervision.alerts.models import (
    AnomalyAlert,
    AnomalyType,
    AlertSeverity,
    AlertStatus,
)
from smartdialer.application.supervision.alerts.alert_sink import DatabaseAlertSink
from smartdialer.application.supervision.telemetry import ReadOnlyTelemetryService
from smartdialer.application.supervision.orchestrator import SupervisoryOrchestrator
from smartdialer.infrastructure.providers.registry import TelecomProviderRegistry
from smartdialer.infrastructure.providers.mock_provider_a import MockProviderA
from smartdialer.infrastructure.recovery.circuit_breaker import CircuitBreakerRegistry

POSTGRES_TEST_URL = os.getenv("POSTGRES_TEST_URL")


@pytest_asyncio.fixture
async def pg_supervision_factory():
    if not POSTGRES_TEST_URL:
        pytest.skip("POSTGRES_TEST_URL environment variable is not set")

    engine = create_async_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False, autoflush=False)
    yield factory

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest.mark.asyncio
async def test_pg_supervisory_alert_persistence_and_idempotency(pg_supervision_factory):
    """Verify live PostgreSQL persistence, idempotency, and lifecycle of supervisory alerts."""
    sink = DatabaseAlertSink(pg_supervision_factory)

    # 1. First emission on PostgreSQL
    alert1 = AnomalyAlert.create(
        source_agent="ProviderHealthAgent",
        anomaly_type=AnomalyType.CIRCUIT_BREAKER_OPEN,
        severity=AlertSeverity.CRITICAL,
        summary="PG Circuit Tripped",
        evidence={"consecutive_failures": 5},
        campaign_id=None,
    )
    assert await sink.emit_alert(alert1) is True

    # Verify directly from PostgreSQL database table
    async with pg_supervision_factory() as session:
        stmt = select(SupervisoryAlertRecord).where(
            SupervisoryAlertRecord.status == AlertStatus.ACTIVE.value
        )
        res = await session.execute(stmt)
        records = res.scalars().all()
        assert len(records) == 1
        assert records[0].alert_id == alert1.alert_id
        assert records[0].anomaly_type == "CIRCUIT_BREAKER_OPEN"

    # 2. Duplicate emission with same anomaly_type and status=ACTIVE (idempotency test)
    alert2 = AnomalyAlert.create(
        source_agent="ProviderHealthAgent",
        anomaly_type=AnomalyType.CIRCUIT_BREAKER_OPEN,
        severity=AlertSeverity.CRITICAL,
        summary="PG Circuit Tripped (Refreshed)",
        evidence={"consecutive_failures": 6},
        campaign_id=None,
    )
    assert await sink.emit_alert(alert2) is True

    active_alerts = await sink.get_active_alerts()
    # Invariant: Must NOT insert duplicate active row; preserves original alert_id
    assert len(active_alerts) == 1
    assert active_alerts[0].alert_id == alert1.alert_id
    assert active_alerts[0].evidence["consecutive_failures"] == 6

    # 3. Resolve alert on PostgreSQL
    assert await sink.resolve_alert(alert1.alert_id) is True
    active_after_resolve = await sink.get_active_alerts()
    assert len(active_after_resolve) == 0

    # 4. Recurring anomaly creates a fresh alert
    alert3 = AnomalyAlert.create(
        source_agent="ProviderHealthAgent",
        anomaly_type=AnomalyType.CIRCUIT_BREAKER_OPEN,
        severity=AlertSeverity.CRITICAL,
        summary="PG Circuit Tripped Again",
        evidence={"consecutive_failures": 7},
        campaign_id=None,
    )
    assert await sink.emit_alert(alert3) is True
    active_reoccurred = await sink.get_active_alerts()
    assert len(active_reoccurred) == 1
    assert active_reoccurred[0].alert_id != alert1.alert_id


@pytest.mark.asyncio
async def test_pg_read_only_telemetry_and_orchestrator(pg_supervision_factory):
    """Verify ReadOnlyTelemetryService and SupervisoryOrchestrator against PostgreSQL 16."""
    now = datetime.now(timezone.utc)

    # Populate PostgreSQL with campaign, agents, and calls
    async with pg_supervision_factory() as session:
        camp = Campaign(
            name="PG Supervisory Campaign",
            status="ACTIVE",
            dialing_mode="PROGRESSIVE",
            max_concurrent_calls=10,
        )
        session.add(camp)
        await session.flush()

        # Add 3 available agents
        for i in range(3):
            ag = Agent(
                campaign_id=camp.id,
                name=f"PG Agent {i}",
                status="AVAILABLE",
                last_heartbeat_at=now,
            )
            session.add(ag)

        # Add 1 active call
        borr = Borrower(campaign_id=camp.id, name="PG Debtor", phone_number="+18005559090")
        session.add(borr)
        await session.flush()

        call = CallRecord(
            campaign_id=camp.id,
            borrower_id=borr.id,
            status="RINGING",
            idempotency_key="key_pg_supervision_01",
        )
        session.add(call)

        # Add a safety decision record
        safety_rec = SafetyDecisionRecord(
            campaign_id=camp.id,
            requested_calls=2,
            approved_calls=2,
            decision="APPROVE",
            reason="Capacity verified on PostgreSQL",
            available_agents=3,
            ringing_calls=1,
        )
        session.add(safety_rec)
        await session.commit()
        campaign_id = camp.id

    # Configure services
    prov_registry = TelecomProviderRegistry()
    mock_a = MockProviderA(name="mock_a", latency_seconds=0.0)
    prov_registry.register(mock_a, set_as_default=True)
    cb_registry = CircuitBreakerRegistry()

    telemetry_service = ReadOnlyTelemetryService(
        session_factory=pg_supervision_factory,
        provider_registry=prov_registry,
        circuit_breaker_registry=cb_registry,
    )
    alert_sink = DatabaseAlertSink(pg_supervision_factory)
    orchestrator = SupervisoryOrchestrator(
        telemetry_service=telemetry_service,
        alert_sink=alert_sink,
    )

    # Execute orchestrator assessment against PostgreSQL
    report = await orchestrator.run_assessment(campaign_id=campaign_id)

    assert report.campaign_id == campaign_id
    assert report.is_complete is True
    assert len(report.agent_results) == 5
    assert report.agent_results["CampaignSupervisorAgent"].evidence["agent_counts"]["available"] == 3
    assert report.agent_results["SafetyAuditAgent"].evidence["metrics"]["active_calls"] == 1
