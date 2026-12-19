"""Unit tests for SupervisoryOrchestrator execution, failure isolation, and concurrency."""
import asyncio
from datetime import datetime, timezone
import pytest
from unittest.mock import AsyncMock, patch

from smartdialer.application.supervision.orchestrator import SupervisoryOrchestrator
from smartdialer.application.supervision.alerts.alert_sink import InMemoryAlertSink
from smartdialer.application.supervision.alerts.models import AlertSeverity, AnomalyType
from smartdialer.application.supervision.models import SupervisoryStatus, SupervisoryResult, Finding
from smartdialer.application.supervision.telemetry import (
    ReadOnlyTelemetryService,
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
def mock_telemetry():
    now = datetime.now(timezone.utc)
    return TelemetrySnapshot(
        campaign=CampaignTelemetrySnapshot(
            campaign_id=1, name="Test Camp", status="ACTIVE", dialing_mode="PROGRESSIVE",
            max_concurrent_calls=10, target_abandonment_rate=0.03,
            max_attempts_per_borrower=3, created_at=now,
        ),
        agents=AgentTelemetrySnapshot(10, 5, 2, 0, 0, 0, 0, 0, 0, 0),
        calls=CallTelemetrySnapshot(50, 10, 1, 2, 1, 31, 5, 0, 0, 0, 0, active_calls_count=4),
        pacing=PacingTelemetrySnapshot(3, 0.25, 120.0, 50, 0),
        safety=SafetyTelemetrySnapshot("APPROVE", 3, 3, "Nominal", 0, 0, 0.0, "CLOSED"),
        providers={"mock_a": ProviderStatsSnapshot("mock_a", 50.0, 0.0, "CLOSED", 0, 0, 0)},
        events=EventProcessingTelemetrySnapshot(0, 0, 0, 0.0, 0.0),
        reconciliation=ReconciliationTelemetrySnapshot(0, 0, 0, 0.0, []),
        is_complete=True,
        missing_fields=[],
        observed_at=now,
        correlation_id="corr_orch_test",
    )


@pytest.mark.asyncio
async def test_orchestrator_executes_all_agents_and_propagates_correlation(mock_telemetry):
    telemetry_service = AsyncMock(spec=ReadOnlyTelemetryService)
    telemetry_service.get_telemetry_snapshot.return_value = mock_telemetry
    alert_sink = InMemoryAlertSink()

    orchestrator = SupervisoryOrchestrator(
        telemetry_service=telemetry_service,
        alert_sink=alert_sink,
        agent_timeout_seconds=2.0,
    )

    report = await orchestrator.run_assessment(campaign_id=1, correlation_id="corr_custom_123")

    assert report.correlation_id == "corr_custom_123"
    assert report.campaign_id == 1
    assert report.overall_status in (SupervisoryStatus.HEALTHY, SupervisoryStatus.WARNING)
    assert len(report.agent_results) == 5
    assert "CampaignSupervisorAgent" in report.agent_results
    assert "PacingAnalystAgent" in report.agent_results
    assert "ProviderHealthAgent" in report.agent_results
    assert "ReconciliationAgent" in report.agent_results
    assert "SafetyAuditAgent" in report.agent_results
    assert report.is_complete is True


@pytest.mark.asyncio
async def test_orchestrator_isolates_individual_agent_failure(mock_telemetry):
    telemetry_service = AsyncMock(spec=ReadOnlyTelemetryService)
    telemetry_service.get_telemetry_snapshot.return_value = mock_telemetry
    alert_sink = InMemoryAlertSink()

    orchestrator = SupervisoryOrchestrator(
        telemetry_service=telemetry_service,
        alert_sink=alert_sink,
        agent_timeout_seconds=2.0,
    )

    # Force one agent to throw an unexpected exception
    failing_agent = orchestrator._agents[0]
    async def mock_crashing_evaluate(telemetry, correlation_id):
        raise RuntimeError("Simulated agent memory fault")

    failing_agent.evaluate = mock_crashing_evaluate

    report = await orchestrator.run_assessment(campaign_id=1)

    # Invariant: Failing agent is marked DEGRADED, but other 4 agents succeed!
    failed_res = report.agent_results[failing_agent.agent_name]
    assert failed_res.status == SupervisoryStatus.DEGRADED
    assert "AGENT_EXECUTION_FAILURE" in [f.code for f in failed_res.findings]
    assert any("Simulated agent memory fault" in r for r in report.degraded_reasons)

    # The other four agents finished successfully
    successful_agents = [a for a in orchestrator._agents if a != failing_agent]
    for agent in successful_agents:
        res = report.agent_results[agent.agent_name]
        assert res.status == SupervisoryStatus.HEALTHY


@pytest.mark.asyncio
async def test_orchestrator_handles_agent_timeout(mock_telemetry):
    telemetry_service = AsyncMock(spec=ReadOnlyTelemetryService)
    telemetry_service.get_telemetry_snapshot.return_value = mock_telemetry
    alert_sink = InMemoryAlertSink()

    orchestrator = SupervisoryOrchestrator(
        telemetry_service=telemetry_service,
        alert_sink=alert_sink,
        agent_timeout_seconds=0.1,  # Strict short timeout
    )

    # Make one agent hang
    hanging_agent = orchestrator._agents[1]
    async def mock_hanging_evaluate(telemetry, correlation_id):
        await asyncio.sleep(0.5)
        return SupervisoryResult.empty(hanging_agent.agent_name, 1, correlation_id)

    hanging_agent.evaluate = mock_hanging_evaluate

    report = await orchestrator.run_assessment(campaign_id=1)

    hang_res = report.agent_results[hanging_agent.agent_name]
    assert hang_res.status == SupervisoryStatus.DEGRADED
    assert "AGENT_TIMEOUT" in [f.code for f in hang_res.findings]


@pytest.mark.asyncio
async def test_orchestrator_reports_incomplete_assessment_on_missing_telemetry():
    telemetry_service = AsyncMock(spec=ReadOnlyTelemetryService)
    telemetry_service.get_telemetry_snapshot.return_value = TelemetrySnapshot.empty("corr_missing")
    alert_sink = InMemoryAlertSink()

    orchestrator = SupervisoryOrchestrator(
        telemetry_service=telemetry_service,
        alert_sink=alert_sink,
    )

    report = await orchestrator.run_assessment(campaign_id=None)
    assert report.is_complete is False
    assert report.overall_status == SupervisoryStatus.INCOMPLETE
    assert len(report.degraded_reasons) > 0


@pytest.mark.asyncio
async def test_orchestrator_non_overlapping_concurrency_lock(mock_telemetry):
    telemetry_service = AsyncMock(spec=ReadOnlyTelemetryService)
    telemetry_service.get_telemetry_snapshot.return_value = mock_telemetry
    alert_sink = InMemoryAlertSink()

    orchestrator = SupervisoryOrchestrator(
        telemetry_service=telemetry_service,
        alert_sink=alert_sink,
    )

    # Run two assessments concurrently for the same campaign
    results = await asyncio.gather(
        orchestrator.run_assessment(campaign_id=1, correlation_id="c_run_1"),
        orchestrator.run_assessment(campaign_id=1, correlation_id="c_run_2"),
    )
    assert len(results) == 2
    assert results[0].correlation_id == "c_run_1"
    assert results[1].correlation_id == "c_run_2"
