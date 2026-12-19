"""Unit tests for the AnomalyDetector and AlertSink implementations."""
from datetime import datetime, timezone, timedelta
import pytest
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession

from smartdialer.domain.models import Base, Campaign
from smartdialer.application.supervision.alerts.models import (
    AnomalyType,
    AlertSeverity,
    AlertStatus,
    AnomalyAlert,
)
from smartdialer.application.supervision.alerts.anomaly_detector import (
    AnomalyDetector,
    AnomalyThresholds,
)
from smartdialer.application.supervision.alerts.alert_sink import (
    InMemoryAlertSink,
    DatabaseAlertSink,
)
from smartdialer.application.supervision.telemetry import (
    TelemetrySnapshot,
    CampaignTelemetrySnapshot,
    AgentTelemetrySnapshot,
    CallTelemetrySnapshot,
    PacingTelemetrySnapshot,
    SafetyTelemetrySnapshot,
    ProviderStatsSnapshot,
    EventProcessingTelemetrySnapshot,
    ReconciliationTelemetrySnapshot,
)


@pytest.fixture
def empty_telemetry_base():
    now = datetime.now(timezone.utc)
    return TelemetrySnapshot(
        campaign=CampaignTelemetrySnapshot(
            campaign_id=1, name="Test", status="ACTIVE", dialing_mode="PREDICTIVE",
            max_concurrent_calls=10, target_abandonment_rate=0.03,
            max_attempts_per_borrower=3, created_at=now,
        ),
        agents=AgentTelemetrySnapshot(10, 5, 2, 0, 0, 0, 0, 0, 0, 0),
        calls=CallTelemetrySnapshot(50, 20, 0, 0, 0, 25, 5, 0, 0, 0, 0, 0),
        pacing=PacingTelemetrySnapshot(0, 0.20, 120.0, 20, 0),
        safety=SafetyTelemetrySnapshot("APPROVE", 2, 2, "OK", 0, 0, 0.0, "CLOSED"),
        providers={
            "mock_a": ProviderStatsSnapshot("mock_a", 50.0, 0.0, "CLOSED", 0, 0, 0)
        },
        events=EventProcessingTelemetrySnapshot(0, 0, 0, 0.0, 0.0),
        reconciliation=ReconciliationTelemetrySnapshot(0, 0, 0, 0.0, []),
        is_complete=True,
        missing_fields=[],
        observed_at=now,
        correlation_id="corr_test",
    )


# ============================================================================
# Ten Mandatory Anomaly Category Tests
# ============================================================================

def test_detect_1_sudden_answer_rate_change(empty_telemetry_base):
    detector = AnomalyDetector()
    t_high = TelemetrySnapshot(
        campaign=empty_telemetry_base.campaign,
        agents=empty_telemetry_base.agents,
        calls=empty_telemetry_base.calls,
        pacing=PacingTelemetrySnapshot(5, 0.75, 120.0, 25, 0),  # > 0.60
        safety=empty_telemetry_base.safety,
        providers=empty_telemetry_base.providers,
        events=empty_telemetry_base.events,
        reconciliation=empty_telemetry_base.reconciliation,
        is_complete=True,
        missing_fields=[],
        observed_at=empty_telemetry_base.observed_at,
        correlation_id="c1",
    )
    alerts = detector.detect_anomalies(t_high)
    types = [a.anomaly_type for a in alerts]
    assert AnomalyType.SUDDEN_ANSWER_RATE_CHANGE in types


def test_detect_2_provider_latency_spike(empty_telemetry_base):
    detector = AnomalyDetector()
    t_lat = TelemetrySnapshot(
        campaign=empty_telemetry_base.campaign,
        agents=empty_telemetry_base.agents,
        calls=empty_telemetry_base.calls,
        pacing=empty_telemetry_base.pacing,
        safety=empty_telemetry_base.safety,
        providers={"mock_a": ProviderStatsSnapshot("mock_a", 950.0, 0.0, "CLOSED", 0, 0, 0)},
        events=empty_telemetry_base.events,
        reconciliation=empty_telemetry_base.reconciliation,
        is_complete=True,
        missing_fields=[],
        observed_at=empty_telemetry_base.observed_at,
        correlation_id="c2",
    )
    alerts = detector.detect_anomalies(t_lat)
    assert any(a.anomaly_type == AnomalyType.PROVIDER_LATENCY_SPIKE and a.severity == AlertSeverity.CRITICAL for a in alerts)


def test_detect_3_provider_failure_rate_spike(empty_telemetry_base):
    detector = AnomalyDetector()
    t_err = TelemetrySnapshot(
        campaign=empty_telemetry_base.campaign,
        agents=empty_telemetry_base.agents,
        calls=empty_telemetry_base.calls,
        pacing=empty_telemetry_base.pacing,
        safety=empty_telemetry_base.safety,
        providers={"mock_a": ProviderStatsSnapshot("mock_a", 80.0, 0.25, "CLOSED", 2, 0, 0)},
        events=empty_telemetry_base.events,
        reconciliation=empty_telemetry_base.reconciliation,
        is_complete=True,
        missing_fields=[],
        observed_at=empty_telemetry_base.observed_at,
        correlation_id="c3",
    )
    alerts = detector.detect_anomalies(t_err)
    assert any(a.anomaly_type == AnomalyType.PROVIDER_FAILURE_RATE_SPIKE for a in alerts)


def test_detect_4_circuit_breaker_open(empty_telemetry_base):
    detector = AnomalyDetector()
    t_cb = TelemetrySnapshot(
        campaign=empty_telemetry_base.campaign,
        agents=empty_telemetry_base.agents,
        calls=empty_telemetry_base.calls,
        pacing=empty_telemetry_base.pacing,
        safety=empty_telemetry_base.safety,
        providers={"mock_a": ProviderStatsSnapshot("mock_a", 80.0, 0.50, "OPEN", 5, 0, 1)},
        events=empty_telemetry_base.events,
        reconciliation=empty_telemetry_base.reconciliation,
        is_complete=True,
        missing_fields=[],
        observed_at=empty_telemetry_base.observed_at,
        correlation_id="c4",
    )
    alerts = detector.detect_anomalies(t_cb)
    assert any(a.anomaly_type == AnomalyType.CIRCUIT_BREAKER_OPEN and a.severity == AlertSeverity.CRITICAL for a in alerts)


def test_detect_5_webhook_processing_backlog(empty_telemetry_base):
    detector = AnomalyDetector()
    t_evt = TelemetrySnapshot(
        campaign=empty_telemetry_base.campaign,
        agents=empty_telemetry_base.agents,
        calls=empty_telemetry_base.calls,
        pacing=empty_telemetry_base.pacing,
        safety=empty_telemetry_base.safety,
        providers=empty_telemetry_base.providers,
        events=EventProcessingTelemetrySnapshot(
            pending_count=35, processing_count=5, failed_count=0,
            oldest_pending_age_seconds=15.0, oldest_processing_age_seconds=2.0
        ),
        reconciliation=empty_telemetry_base.reconciliation,
        is_complete=True,
        missing_fields=[],
        observed_at=empty_telemetry_base.observed_at,
        correlation_id="c5",
    )
    alerts = detector.detect_anomalies(t_evt)
    assert any(a.anomaly_type == AnomalyType.WEBHOOK_PROCESSING_BACKLOG for a in alerts)


def test_detect_6_reconciliation_backlog(empty_telemetry_base):
    detector = AnomalyDetector()
    t_recon = TelemetrySnapshot(
        campaign=empty_telemetry_base.campaign,
        agents=empty_telemetry_base.agents,
        calls=empty_telemetry_base.calls,
        pacing=empty_telemetry_base.pacing,
        safety=empty_telemetry_base.safety,
        providers=empty_telemetry_base.providers,
        events=empty_telemetry_base.events,
        reconciliation=ReconciliationTelemetrySnapshot(
            unresolved_count=8, quarantined_agents_count=4,
            under_reconciliation_borrowers_count=8, oldest_unresolved_seconds=200.0,
            unresolved_cases=[]
        ),
        is_complete=True,
        missing_fields=[],
        observed_at=empty_telemetry_base.observed_at,
        correlation_id="c6",
    )
    alerts = detector.detect_anomalies(t_recon)
    assert any(a.anomaly_type == AnomalyType.RECONCILIATION_BACKLOG for a in alerts)


def test_detect_7_excessive_submission_unknown(empty_telemetry_base):
    detector = AnomalyDetector()
    t_sub = TelemetrySnapshot(
        campaign=empty_telemetry_base.campaign,
        agents=empty_telemetry_base.agents,
        calls=CallTelemetrySnapshot(
            total_count=50, queued_count=10, initiated_count=0, ringing_count=0,
            answered_count=0, completed_count=30, failed_count=6, cancelled_count=0,
            reconciliation_required_count=0, reconciliation_escalated_count=0,
            submission_unknown_count=4, active_calls_count=0
        ),
        pacing=empty_telemetry_base.pacing,
        safety=empty_telemetry_base.safety,
        providers=empty_telemetry_base.providers,
        events=empty_telemetry_base.events,
        reconciliation=empty_telemetry_base.reconciliation,
        is_complete=True,
        missing_fields=[],
        observed_at=empty_telemetry_base.observed_at,
        correlation_id="c7",
    )
    alerts = detector.detect_anomalies(t_sub)
    assert any(a.anomaly_type == AnomalyType.EXCESSIVE_SUBMISSION_UNKNOWN for a in alerts)


def test_detect_8_excessive_stale_heartbeats(empty_telemetry_base):
    detector = AnomalyDetector()
    t_hb = TelemetrySnapshot(
        campaign=empty_telemetry_base.campaign,
        agents=AgentTelemetrySnapshot(10, 5, 2, 0, 0, 0, 0, 0, 0, stale_heartbeat_count=4),
        calls=empty_telemetry_base.calls,
        pacing=empty_telemetry_base.pacing,
        safety=empty_telemetry_base.safety,
        providers=empty_telemetry_base.providers,
        events=empty_telemetry_base.events,
        reconciliation=empty_telemetry_base.reconciliation,
        is_complete=True,
        missing_fields=[],
        observed_at=empty_telemetry_base.observed_at,
        correlation_id="c8",
    )
    alerts = detector.detect_anomalies(t_hb)
    assert any(a.anomaly_type == AnomalyType.EXCESSIVE_STALE_HEARTBEATS for a in alerts)


def test_detect_9_campaign_throughput_collapse(empty_telemetry_base):
    detector = AnomalyDetector()
    # 20 failed out of 25 terminal calls (80% failure rate)
    t_collapse = TelemetrySnapshot(
        campaign=empty_telemetry_base.campaign,
        agents=empty_telemetry_base.agents,
        calls=CallTelemetrySnapshot(
            total_count=50, queued_count=10, initiated_count=0, ringing_count=0,
            answered_count=0, completed_count=5, failed_count=20, cancelled_count=0,
            reconciliation_required_count=0, reconciliation_escalated_count=0,
            submission_unknown_count=0, active_calls_count=0
        ),
        pacing=empty_telemetry_base.pacing,
        safety=empty_telemetry_base.safety,
        providers=empty_telemetry_base.providers,
        events=empty_telemetry_base.events,
        reconciliation=empty_telemetry_base.reconciliation,
        is_complete=True,
        missing_fields=[],
        observed_at=empty_telemetry_base.observed_at,
        correlation_id="c9",
    )
    alerts = detector.detect_anomalies(t_collapse)
    assert any(a.anomaly_type == AnomalyType.CAMPAIGN_THROUGHPUT_COLLAPSE for a in alerts)


def test_detect_10_safety_invariant_violation(empty_telemetry_base):
    detector = AnomalyDetector()
    # Concurrency limit is 10, active calls is 15 (overdial)
    t_safety = TelemetrySnapshot(
        campaign=empty_telemetry_base.campaign,  # max_concurrent = 10
        agents=empty_telemetry_base.agents,
        calls=CallTelemetrySnapshot(
            total_count=50, queued_count=10, initiated_count=5, ringing_count=7,
            answered_count=3, completed_count=25, failed_count=5, cancelled_count=0,
            reconciliation_required_count=0, reconciliation_escalated_count=0,
            submission_unknown_count=0, active_calls_count=15  # > 10!
        ),
        pacing=empty_telemetry_base.pacing,
        safety=empty_telemetry_base.safety,
        providers=empty_telemetry_base.providers,
        events=empty_telemetry_base.events,
        reconciliation=empty_telemetry_base.reconciliation,
        is_complete=True,
        missing_fields=[],
        observed_at=empty_telemetry_base.observed_at,
        correlation_id="c10",
    )
    alerts = detector.detect_anomalies(t_safety)
    assert any(a.anomaly_type == AnomalyType.SAFETY_INVARIANT_VIOLATION and a.severity == AlertSeverity.CRITICAL for a in alerts)


# ============================================================================
# Alert Sink Idempotency & Lifecycle Tests
# ============================================================================

@pytest.mark.asyncio
async def test_in_memory_alert_sink_idempotency_and_resolution():
    sink = InMemoryAlertSink()
    alert1 = AnomalyAlert.create(
        source_agent="ProviderHealthAgent",
        anomaly_type=AnomalyType.CIRCUIT_BREAKER_OPEN,
        severity=AlertSeverity.CRITICAL,
        summary="Circuit open",
        evidence={"failures": 5},
        campaign_id=1,
    )

    # First emission
    assert await sink.emit_alert(alert1) is True
    active = await sink.get_active_alerts(campaign_id=1)
    assert len(active) == 1
    original_id = active[0].alert_id

    # Second emission with same (campaign_id, anomaly_type)
    alert2 = AnomalyAlert.create(
        source_agent="ProviderHealthAgent",
        anomaly_type=AnomalyType.CIRCUIT_BREAKER_OPEN,
        severity=AlertSeverity.CRITICAL,
        summary="Circuit open refreshed",
        evidence={"failures": 6},
        campaign_id=1,
    )
    assert await sink.emit_alert(alert2) is True
    active_after = await sink.get_active_alerts(campaign_id=1)
    # Deduplication check: count remains 1, alert_id preserved
    assert len(active_after) == 1
    assert active_after[0].alert_id == original_id
    assert active_after[0].evidence["failures"] == 6

    # Resolve alert
    assert await sink.resolve_alert(original_id) is True
    active_resolved = await sink.get_active_alerts(campaign_id=1)
    assert len(active_resolved) == 0

    # Recurrence after resolution: creates fresh active alert
    alert3 = AnomalyAlert.create(
        source_agent="ProviderHealthAgent",
        anomaly_type=AnomalyType.CIRCUIT_BREAKER_OPEN,
        severity=AlertSeverity.CRITICAL,
        summary="Circuit open again",
        evidence={"failures": 7},
        campaign_id=1,
    )
    assert await sink.emit_alert(alert3) is True
    active_recurred = await sink.get_active_alerts(campaign_id=1)
    assert len(active_recurred) == 1
    assert active_recurred[0].alert_id != original_id


@pytest.mark.asyncio
async def test_database_alert_sink_persistence_and_idempotency():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    sink = DatabaseAlertSink(session_factory)

    # First emission
    alert1 = AnomalyAlert.create(
        source_agent="ProviderHealthAgent",
        anomaly_type=AnomalyType.PROVIDER_LATENCY_SPIKE,
        severity=AlertSeverity.HIGH,
        summary="Latency 500ms",
        evidence={"latency_ms": 500.0},
        campaign_id=None,
    )
    ok = await sink.emit_alert(alert1)
    assert ok is True

    active = await sink.get_active_alerts()
    assert len(active) == 1
    orig_id = active[0].alert_id

    # Duplicate polling emission
    alert2 = AnomalyAlert.create(
        source_agent="ProviderHealthAgent",
        anomaly_type=AnomalyType.PROVIDER_LATENCY_SPIKE,
        severity=AlertSeverity.CRITICAL,
        summary="Latency 850ms",
        evidence={"latency_ms": 850.0},
        campaign_id=None,
    )
    ok2 = await sink.emit_alert(alert2)
    assert ok2 is True

    active2 = await sink.get_active_alerts()
    assert len(active2) == 1
    assert active2[0].alert_id == orig_id
    assert active2[0].severity == AlertSeverity.CRITICAL
    assert active2[0].evidence["latency_ms"] == 850.0

    # Resolve alert
    assert await sink.resolve_alert(orig_id) is True
    active3 = await sink.get_active_alerts()
    assert len(active3) == 0

    await engine.dispose()
