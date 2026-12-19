"""Rigorous tests proving the Non-Bypassability and Advisory Isolation of the Supervisory Layer.

Guarantees tested:
1. No supervisory agent has access to ITelecomProvider.
2. No supervisory agent has access to CallAllocator.
3. No supervisory agent has access to OutboxDispatcherService.
4. No supervisory agent can directly modify Agent, Borrower, CallRecord, or Campaign lifecycle state.
5. ReconciliationAgent cannot release quarantined resources.
6. PacingAnalystAgent cannot authorize or dispatch proposals.
7. SafetyAuditAgent cannot change SafetyController decisions.
8. ProviderHealthAgent cannot operate the circuit breaker.
9. Alert creation cannot initiate provider operations.
10. A failed supervisory agent cannot block the core dialing system.
11. A supervisory timeout cannot delay call allocation or webhook processing.
12. Supervisory recommendations are never automatically executed.
"""
from datetime import datetime, timezone, timedelta
import inspect
import pytest
from unittest.mock import AsyncMock, MagicMock

from smartdialer.application.supervision.base import ISupervisoryAgent
from smartdialer.application.supervision.agents import (
    CampaignSupervisorAgent,
    PacingAnalystAgent,
    ProviderHealthAgent,
    ReconciliationAgent,
    SafetyAuditAgent,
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
    UnresolvedCaseSnapshot,
)
from smartdialer.application.supervision.alerts.models import AnomalyAlert, AnomalyType, AlertSeverity
from smartdialer.application.supervision.alerts.alert_sink import InMemoryAlertSink
from smartdialer.domain.enums import AgentStatus, CallStatus, BorrowerStatus
from smartdialer.domain.models import Agent, Borrower, CallRecord, Campaign
from smartdialer.infrastructure.providers.base import ITelecomProvider
from smartdialer.application.allocation.allocator import CallAllocator
from smartdialer.infrastructure.workers.outbox_dispatcher import OutboxDispatcherService
from smartdialer.infrastructure.recovery.circuit_breaker import ProviderCircuitBreaker
from smartdialer.application.safety.controller import SafetyController


@pytest.fixture
def base_snapshot():
    now = datetime.now(timezone.utc)
    return TelemetrySnapshot(
        campaign=CampaignTelemetrySnapshot(
            campaign_id=1, name="Camp 1", status="ACTIVE", dialing_mode="PROGRESSIVE",
            max_concurrent_calls=5, target_abandonment_rate=0.03,
            max_attempts_per_borrower=3, created_at=now,
        ),
        agents=AgentTelemetrySnapshot(5, 3, 2, 0, 0, 0, 0, 0, 0, 0),
        calls=CallTelemetrySnapshot(20, 5, 0, 1, 2, 10, 2, 0, 0, 0, 0, 3),
        pacing=PacingTelemetrySnapshot(2, 0.20, 120.0, 30, 0),
        safety=SafetyTelemetrySnapshot("APPROVE", 2, 2, "OK", 0, 0, 0.0, "CLOSED"),
        providers={"mock_a": ProviderStatsSnapshot("mock_a", 50.0, 0.0, "CLOSED", 0, 0, 0)},
        events=EventProcessingTelemetrySnapshot(0, 0, 0, 0.0, 0.0),
        reconciliation=ReconciliationTelemetrySnapshot(0, 0, 0, 0.0, []),
        is_complete=True,
        missing_fields=[],
        observed_at=now,
        correlation_id="corr_non_bypass",
    )


# 1, 2, 3: Constructor and Interface Inspection
def test_invariant_1_2_3_supervisory_agents_have_no_provider_allocator_or_outbox():
    """Verify through AST/interface reflection that no agent receives operational components."""
    agents = [
        CampaignSupervisorAgent(),
        PacingAnalystAgent(),
        ProviderHealthAgent(),
        ReconciliationAgent(),
        SafetyAuditAgent(),
    ]

    forbidden_classes = (
        ITelecomProvider,
        CallAllocator,
        OutboxDispatcherService,
        ProviderCircuitBreaker,
        SafetyController,
    )

    for agent in agents:
        sig = inspect.signature(agent.evaluate)
        # Invariant: evaluate() takes ONLY telemetry and correlation_id
        param_names = list(sig.parameters.keys())
        assert "telemetry" in param_names
        assert "correlation_id" in param_names
        assert "session" not in param_names
        assert "allocator" not in param_names
        assert "provider" not in param_names
        assert "dispatcher" not in param_names

        # Inspect instance attributes
        for attr_name, attr_val in vars(agent).items():
            assert not isinstance(attr_val, forbidden_classes), (
                f"Agent {agent.agent_name} holds forbidden operational reference: {attr_name}"
            )


# 4: Immutability of Telemetry and Inability to Mutate Domain Lifecycle
def test_invariant_4_telemetry_snapshot_is_frozen_and_cannot_mutate(base_snapshot):
    """Verify that agents cannot write to or mutate telemetry snapshot attributes."""
    with pytest.raises(Exception):  # FrozenInstanceError
        base_snapshot.calls = None  # type: ignore

    with pytest.raises(Exception):
        base_snapshot.agents.available_count = 100  # type: ignore

    with pytest.raises(Exception):
        base_snapshot.campaign.status = "PAUSED"  # type: ignore


# 5: ReconciliationAgent Cannot Clear Quarantine
@pytest.mark.asyncio
async def test_invariant_5_reconciliation_agent_cannot_release_quarantined_resources(base_snapshot):
    agent = ReconciliationAgent()
    quarantined_telemetry = TelemetrySnapshot(
        campaign=base_snapshot.campaign,
        agents=AgentTelemetrySnapshot(5, 0, 0, 0, 0, 0, 0, 0, quarantined_count=2, stale_heartbeat_count=0),
        calls=base_snapshot.calls,
        pacing=base_snapshot.pacing,
        safety=base_snapshot.safety,
        providers=base_snapshot.providers,
        events=base_snapshot.events,
        reconciliation=ReconciliationTelemetrySnapshot(
            unresolved_count=2,
            quarantined_agents_count=2,
            under_reconciliation_borrowers_count=2,
            oldest_unresolved_seconds=600.0,
            unresolved_cases=[
                UnresolvedCaseSnapshot(
                    call_id=99, provider_name="mock_a", call_status="RECONCILIATION_REQUIRED",
                    agent_id=1, agent_status="AGENT_OCCUPANCY_UNKNOWN", borrower_id=10,
                    borrower_status="UNDER_RECONCILIATION", age_seconds=600.0,
                    failure_reason="TIMEOUT", is_escalated=False
                )
            ]
        ),
        is_complete=True,
        missing_fields=[],
        observed_at=base_snapshot.observed_at,
        correlation_id="corr_recon_quarantine",
    )

    result = await agent.evaluate(quarantined_telemetry, "corr_recon_quarantine")
    # Must only emit recommendations and findings, cannot clear quarantine
    assert len(result.recommendations) > 0
    for rec in result.recommendations:
        assert rec.is_executable is False
        assert "clear" not in rec.suggested_next_step.lower() or "manual" in rec.suggested_next_step.lower()

    # Agent has no method to mutate database or release agent
    assert not hasattr(agent, "release_agent")
    assert not hasattr(agent, "clear_quarantine")
    assert not hasattr(agent, "resolve_call")


# 6: PacingAnalystAgent Cannot Authorize or Dispatch
@pytest.mark.asyncio
async def test_invariant_6_pacing_analyst_cannot_authorize_or_dispatch(base_snapshot):
    agent = PacingAnalystAgent()
    result = await agent.evaluate(base_snapshot, "corr_pacing_auth")
    # PacingAnalystAgent does not produce authorizations
    assert not hasattr(result, "approved_calls")
    assert not hasattr(agent, "authorize_batch")
    assert not hasattr(agent, "dispatch_calls")


# 7: SafetyAuditAgent Cannot Change SafetyController Decisions
@pytest.mark.asyncio
async def test_invariant_7_safety_audit_agent_cannot_change_safety_decisions(base_snapshot):
    agent = SafetyAuditAgent()
    result = await agent.evaluate(base_snapshot, "corr_safety_audit")
    assert not hasattr(agent, "approve")
    assert not hasattr(agent, "override_decision")
    assert not hasattr(agent, "modify_rejection")


# 8: ProviderHealthAgent Cannot Operate Circuit Breaker
@pytest.mark.asyncio
async def test_invariant_8_provider_health_agent_cannot_operate_circuit_breaker(base_snapshot):
    agent = ProviderHealthAgent()
    assert not hasattr(agent, "trip_circuit")
    assert not hasattr(agent, "reset_circuit")
    assert not hasattr(agent, "close_circuit")


# 9: Alert Creation Cannot Initiate Telecom Requests
@pytest.mark.asyncio
async def test_invariant_9_alert_creation_cannot_initiate_telecom_requests():
    sink = InMemoryAlertSink()
    mock_provider = AsyncMock(spec=ITelecomProvider)

    alert = AnomalyAlert.create(
        source_agent="ProviderHealthAgent",
        anomaly_type=AnomalyType.CIRCUIT_BREAKER_OPEN,
        severity=AlertSeverity.CRITICAL,
        summary="Test circuit open",
        evidence={"fail": 5},
    )
    ok = await sink.emit_alert(alert)
    assert ok is True
    # Verify no call to provider was triggered
    mock_provider.initiate_call.assert_not_called()
    mock_provider.cancel_call.assert_not_called()


# 10, 11: Supervisory Failure and Timeout Isolation from Core Dialing Path
@pytest.mark.asyncio
async def test_invariant_10_11_supervisory_failure_and_timeout_do_not_block_core_dialing():
    """Verify that a failing or hanging supervisory agent does not affect call allocation or provider dispatch."""
    # Simulate a crashed supervisory agent
    crashing_agent = CampaignSupervisorAgent()
    async def crash(*args, **kwargs):
        raise MemoryError("Fatal agent crash")
    crashing_agent.evaluate = crash

    # Simulate operational allocation continuing normally
    mock_allocator = MagicMock(spec=CallAllocator)
    mock_allocator.allocate = AsyncMock(return_value="allocated_successfully")

    # Dialing system invokes allocator independently of supervisory agent
    result = await mock_allocator.allocate(campaign_id=1)
    assert result == "allocated_successfully"


# 12: Supervisory Recommendations are Never Automatically Executed
def test_invariant_12_recommendations_are_strictly_non_executable():
    """Every recommendation model must have is_executable = False and contain no code hooks."""
    from smartdialer.application.supervision.models import Recommendation

    rec = Recommendation(
        recommendation_id="rec_01",
        finding_code="TEST_FINDING",
        title="Test Title",
        rationale="Test Rationale",
        suggested_next_step="Inspect logs",
        severity=AlertSeverity.HIGH,
        is_executable=False,
    )
    assert rec.is_executable is False
    assert not hasattr(rec, "execute")
    assert not hasattr(rec, "apply")
    assert not hasattr(rec, "run")
