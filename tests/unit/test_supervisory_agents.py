"""Unit tests for the five Bounded Supervisory Agents."""
from datetime import datetime, timezone, timedelta
import pytest

from smartdialer.application.supervision.agents import (
    CampaignSupervisorAgent,
    PacingAnalystAgent,
    ProviderHealthAgent,
    ReconciliationAgent,
    SafetyAuditAgent,
)
from smartdialer.application.supervision.models import SupervisoryStatus
from smartdialer.application.supervision.alerts.models import AlertSeverity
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


@pytest.fixture
def nominal_telemetry():
    """Nominal, fully healthy telemetry snapshot."""
    now = datetime.now(timezone.utc)
    return TelemetrySnapshot(
        campaign=CampaignTelemetrySnapshot(
            campaign_id=1,
            name="Test Campaign",
            status="ACTIVE",
            dialing_mode="PREDICTIVE",
            max_concurrent_calls=10,
            target_abandonment_rate=0.03,
            max_attempts_per_borrower=3,
            created_at=now - timedelta(hours=1),
        ),
        agents=AgentTelemetrySnapshot(
            total_count=10,
            available_count=5,
            connected_count=3,
            reserved_count=1,
            dialing_count=1,
            wrap_up_count=0,
            paused_count=0,
            offline_count=0,
            quarantined_count=0,
            stale_heartbeat_count=0,
        ),
        calls=CallTelemetrySnapshot(
            total_count=100,
            queued_count=50,
            initiated_count=1,
            ringing_count=2,
            answered_count=3,
            completed_count=80,
            failed_count=10,
            cancelled_count=4,
            reconciliation_required_count=0,
            reconciliation_escalated_count=0,
            submission_unknown_count=0,
            active_calls_count=6,
        ),
        pacing=PacingTelemetrySnapshot(
            latest_proposed_calls=4,
            ewma_answer_rate=0.25,
            ewma_talk_time=120.0,
            sample_count=50,
            consecutive_zero_proposals=0,
        ),
        safety=SafetyTelemetrySnapshot(
            latest_decision="APPROVE",
            latest_approved_calls=4,
            latest_requested_calls=4,
            latest_reason="Nominal capacity",
            recent_rejections_count=0,
            recent_fallbacks_count=0,
            availability_drop_rate=0.0,
            circuit_state="CLOSED",
        ),
        providers={
            "mock_a": ProviderStatsSnapshot(
                provider_name="mock_a",
                latency_ms=85.0,
                error_rate=0.01,
                circuit_state="CLOSED",
                consecutive_failures=0,
                timeout_count=0,
                open_transitions_count=0,
            )
        },
        events=EventProcessingTelemetrySnapshot(
            pending_count=2,
            processing_count=1,
            failed_count=0,
            oldest_pending_age_seconds=1.5,
            oldest_processing_age_seconds=0.8,
        ),
        reconciliation=ReconciliationTelemetrySnapshot(
            unresolved_count=0,
            quarantined_agents_count=0,
            under_reconciliation_borrowers_count=0,
            oldest_unresolved_seconds=0.0,
            unresolved_cases=[],
        ),
        is_complete=True,
        missing_fields=[],
        observed_at=now,
        correlation_id="corr_test_nominal",
    )


# ============================================================================
# AGENT 1: CampaignSupervisorAgent Tests
# ============================================================================

@pytest.mark.asyncio
async def test_campaign_supervisor_detects_zero_eligible_agents(nominal_telemetry):
    agent = CampaignSupervisorAgent()
    # Modify telemetry to zero available and zero connected agents
    zero_agent_telemetry = TelemetrySnapshot(
        campaign=nominal_telemetry.campaign,
        agents=AgentTelemetrySnapshot(
            total_count=5, available_count=0, connected_count=0, reserved_count=0,
            dialing_count=0, wrap_up_count=0, paused_count=5, offline_count=0,
            quarantined_count=0, stale_heartbeat_count=0
        ),
        calls=nominal_telemetry.calls,
        pacing=nominal_telemetry.pacing,
        safety=nominal_telemetry.safety,
        providers=nominal_telemetry.providers,
        events=nominal_telemetry.events,
        reconciliation=nominal_telemetry.reconciliation,
        is_complete=True,
        missing_fields=[],
        observed_at=nominal_telemetry.observed_at,
        correlation_id="corr_test_zero_agents",
    )

    result = await agent.evaluate(zero_agent_telemetry, "corr_test_zero_agents")
    assert result.status in (SupervisoryStatus.DEGRADED, SupervisoryStatus.WARNING)
    codes = [f.code for f in result.findings]
    assert "ACTIVE_CAMPAIGN_NO_ELIGIBLE_AGENTS" in codes
    assert len(result.recommendations) > 0
    assert result.recommendations[0].is_executable is False


@pytest.mark.asyncio
async def test_campaign_supervisor_detects_stalled_throughput(nominal_telemetry):
    agent = CampaignSupervisorAgent()
    # Available agents present and queued calls present, but 0 active calls
    stalled_telemetry = TelemetrySnapshot(
        campaign=nominal_telemetry.campaign,
        agents=nominal_telemetry.agents,
        calls=CallTelemetrySnapshot(
            total_count=50, queued_count=50, initiated_count=0, ringing_count=0,
            answered_count=0, completed_count=0, failed_count=0, cancelled_count=0,
            reconciliation_required_count=0, reconciliation_escalated_count=0,
            submission_unknown_count=0, active_calls_count=0,
        ),
        pacing=nominal_telemetry.pacing,
        safety=nominal_telemetry.safety,
        providers=nominal_telemetry.providers,
        events=nominal_telemetry.events,
        reconciliation=nominal_telemetry.reconciliation,
        is_complete=True,
        missing_fields=[],
        observed_at=nominal_telemetry.observed_at,
        correlation_id="corr_test_stalled",
    )

    result = await agent.evaluate(stalled_telemetry, "corr_test_stalled")
    assert result.status == SupervisoryStatus.DEGRADED
    codes = [f.code for f in result.findings]
    assert "STALLED_CAMPAIGN_THROUGHPUT" in codes


# ============================================================================
# AGENT 2: PacingAnalystAgent Tests
# ============================================================================

@pytest.mark.asyncio
async def test_pacing_analyst_explains_approved_and_clamped_pacing(nominal_telemetry):
    agent = PacingAnalystAgent()
    # Test nominal approval
    res_nominal = await agent.evaluate(nominal_telemetry, "corr_pacing_1")
    assert res_nominal.status == SupervisoryStatus.HEALTHY
    assert len(res_nominal.findings) == 0

    # Test clamped pacing proposal
    clamped_telemetry = TelemetrySnapshot(
        campaign=nominal_telemetry.campaign,
        agents=nominal_telemetry.agents,
        calls=nominal_telemetry.calls,
        pacing=nominal_telemetry.pacing,
        safety=SafetyTelemetrySnapshot(
            latest_decision="REDUCE",
            latest_approved_calls=2,
            latest_requested_calls=6,
            latest_reason="Overdial ceiling protection",
            recent_rejections_count=0,
            recent_fallbacks_count=0,
            availability_drop_rate=0.0,
            circuit_state="CLOSED",
        ),
        providers=nominal_telemetry.providers,
        events=nominal_telemetry.events,
        reconciliation=nominal_telemetry.reconciliation,
        is_complete=True,
        missing_fields=[],
        observed_at=nominal_telemetry.observed_at,
        correlation_id="corr_pacing_clamped",
    )
    res_clamped = await agent.evaluate(clamped_telemetry, "corr_pacing_clamped")
    codes = [f.code for f in res_clamped.findings]
    assert "SAFETY_CLAMPED_PACING_PROPOSAL" in codes
    assert res_clamped.findings[0].evidence["approved_calls"] == 2


@pytest.mark.asyncio
async def test_pacing_analyst_detects_repeated_zero_proposals(nominal_telemetry):
    agent = PacingAnalystAgent()
    zero_pacing_telemetry = TelemetrySnapshot(
        campaign=nominal_telemetry.campaign,
        agents=nominal_telemetry.agents,  # available agents = 5
        calls=nominal_telemetry.calls,
        pacing=PacingTelemetrySnapshot(
            latest_proposed_calls=0,
            ewma_answer_rate=0.25,
            ewma_talk_time=120.0,
            sample_count=50,
            consecutive_zero_proposals=4,  # Repeated zero proposals
        ),
        safety=nominal_telemetry.safety,
        providers=nominal_telemetry.providers,
        events=nominal_telemetry.events,
        reconciliation=nominal_telemetry.reconciliation,
        is_complete=True,
        missing_fields=[],
        observed_at=nominal_telemetry.observed_at,
        correlation_id="corr_pacing_zero",
    )
    res = await agent.evaluate(zero_pacing_telemetry, "corr_pacing_zero")
    assert res.status == SupervisoryStatus.WARNING
    codes = [f.code for f in res.findings]
    assert "REPEATED_ZERO_CALL_PROPOSALS" in codes


# ============================================================================
# AGENT 3: ProviderHealthAgent Tests
# ============================================================================

@pytest.mark.asyncio
async def test_provider_health_detects_latency_and_circuit_open(nominal_telemetry):
    agent = ProviderHealthAgent()
    # Test circuit OPEN and latency spike
    degraded_providers = {
        "mock_a": ProviderStatsSnapshot(
            provider_name="mock_a",
            latency_ms=1200.0,  # Critical latency
            error_rate=0.25,    # High error rate
            circuit_state="OPEN", # Critical
            consecutive_failures=6,
            timeout_count=3,
            open_transitions_count=2,
        )
    }
    prov_telemetry = TelemetrySnapshot(
        campaign=nominal_telemetry.campaign,
        agents=nominal_telemetry.agents,
        calls=nominal_telemetry.calls,
        pacing=nominal_telemetry.pacing,
        safety=nominal_telemetry.safety,
        providers=degraded_providers,
        events=nominal_telemetry.events,
        reconciliation=nominal_telemetry.reconciliation,
        is_complete=True,
        missing_fields=[],
        observed_at=nominal_telemetry.observed_at,
        correlation_id="corr_prov_open",
    )

    res = await agent.evaluate(prov_telemetry, "corr_prov_open")
    assert res.status == SupervisoryStatus.CRITICAL
    codes = [f.code for f in res.findings]
    assert "CIRCUIT_BREAKER_OPEN" in codes
    assert "PROVIDER_LATENCY_SPIKE" in codes
    assert "PROVIDER_FAILURE_RATE_SPIKE" in codes


# ============================================================================
# AGENT 4: ReconciliationAgent Tests
# ============================================================================

@pytest.mark.asyncio
async def test_reconciliation_agent_identifies_escalated_and_quarantined_calls(nominal_telemetry):
    agent = ReconciliationAgent()
    unresolved_cases = [
        UnresolvedCaseSnapshot(
            call_id=101,
            provider_name="mock_a",
            call_status="RECONCILIATION_ESCALATED",
            agent_id=5,
            agent_status="AGENT_OCCUPANCY_UNKNOWN",
            borrower_id=42,
            borrower_status="UNDER_RECONCILIATION",
            age_seconds=450.0,
            failure_reason="CONTRADICTORY_ANSWERED_EVIDENCE_AFTER_AMBIGUOUS_COMPLETION",
            is_escalated=True,
        ),
        UnresolvedCaseSnapshot(
            call_id=102,
            provider_name="mock_a",
            call_status="RECONCILIATION_REQUIRED",
            agent_id=6,
            agent_status="AVAILABLE",  # Anomaly: premature release!
            borrower_id=43,
            borrower_status="UNDER_RECONCILIATION",
            age_seconds=65.0,
            failure_reason="AMBIGUOUS_COMPLETION",
            is_escalated=False,
        ),
    ]

    recon_telemetry = TelemetrySnapshot(
        campaign=nominal_telemetry.campaign,
        agents=nominal_telemetry.agents,
        calls=nominal_telemetry.calls,
        pacing=nominal_telemetry.pacing,
        safety=nominal_telemetry.safety,
        providers=nominal_telemetry.providers,
        events=nominal_telemetry.events,
        reconciliation=ReconciliationTelemetrySnapshot(
            unresolved_count=2,
            quarantined_agents_count=1,
            under_reconciliation_borrowers_count=2,
            oldest_unresolved_seconds=450.0,
            unresolved_cases=unresolved_cases,
        ),
        is_complete=True,
        missing_fields=[],
        observed_at=nominal_telemetry.observed_at,
        correlation_id="corr_recon_test",
    )

    res = await agent.evaluate(recon_telemetry, "corr_recon_test")
    assert res.status == SupervisoryStatus.CRITICAL
    codes = [f.code for f in res.findings]
    assert "RECONCILIATION_ESCALATED_CASES_PRESENT" in codes
    assert "PREMATURE_AGENT_RELEASE_ANOMALY" in codes
    assert "RECONCILIATION_BACKLOG" in codes
    assert len(res.recommendations) > 0


# ============================================================================
# AGENT 5: SafetyAuditAgent Tests
# ============================================================================

@pytest.mark.asyncio
async def test_safety_audit_detects_overdial_and_orphan_calls(nominal_telemetry):
    agent = SafetyAuditAgent()
    # Concurrency limit is 10, but active calls is 14; answered calls is 3 with 0 connected agents
    violation_calls = CallTelemetrySnapshot(
        total_count=100, queued_count=50, initiated_count=2, ringing_count=9,
        answered_count=3, completed_count=80, failed_count=6, cancelled_count=0,
        reconciliation_required_count=0, reconciliation_escalated_count=0,
        submission_unknown_count=0, active_calls_count=14,  # > 10 (overdial!)
    )
    violation_agents = AgentTelemetrySnapshot(
        total_count=10, available_count=2,
        connected_count=0,  # 0 connected agents despite 3 answered calls (orphan!)
        reserved_count=0, dialing_count=0, wrap_up_count=0, paused_count=0,
        offline_count=5, quarantined_count=0, stale_heartbeat_count=3,  # Stale heartbeats!
    )

    audit_telemetry = TelemetrySnapshot(
        campaign=nominal_telemetry.campaign,  # max_concurrent = 10
        agents=violation_agents,
        calls=violation_calls,
        pacing=nominal_telemetry.pacing,
        safety=nominal_telemetry.safety,
        providers=nominal_telemetry.providers,
        events=nominal_telemetry.events,
        reconciliation=nominal_telemetry.reconciliation,
        is_complete=True,
        missing_fields=[],
        observed_at=nominal_telemetry.observed_at,
        correlation_id="corr_audit_violation",
    )

    res = await agent.evaluate(audit_telemetry, "corr_audit_violation")
    assert res.status == SupervisoryStatus.CRITICAL
    codes = [f.code for f in res.findings]
    assert "OVERDIAL_CEILING_VIOLATION" in codes
    assert "EXCESSIVE_STALE_HEARTBEATS" in codes
    assert "ORPHAN_CONNECTED_CALL_INVARIANT_VIOLATION" in codes


@pytest.mark.asyncio
async def test_missing_telemetry_produces_incomplete_assessment():
    agent = SafetyAuditAgent()
    empty_telemetry = TelemetrySnapshot.empty("corr_empty")
    res = await agent.evaluate(empty_telemetry, "corr_empty")
    assert res.status == SupervisoryStatus.INCOMPLETE
    assert res.is_telemetry_complete is False
    codes = [f.code for f in res.findings]
    assert "INCOMPLETE_SAFETY_AUDIT_TELEMETRY" in codes
