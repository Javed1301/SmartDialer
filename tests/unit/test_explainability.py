"""Unit tests for the deterministic explainability generators."""
import pytest
from smartdialer.application.pacing.models import PacingCalculationBreakdown, PacingProposal
from smartdialer.application.safety.models import SafetyDecisionResult, AuthoritativeCampaignState
from smartdialer.domain.enums import SafetyDecisionType
from smartdialer.application.supervision.explainability import (
    PacingExplainer,
    SafetyExplainer,
    ProviderExplainer,
    ReconciliationExplainer,
)
from smartdialer.application.supervision.telemetry import (
    ProviderStatsSnapshot,
    UnresolvedCaseSnapshot,
)


def test_pacing_explainer_matches_breakdown_without_invented_numbers():
    breakdown = PacingCalculationBreakdown(
        expected_freed_agents=2.5,
        total_expected_capacity=6.5,
        pending_answers_in_flight=1.2,
        net_available_capacity=5.3,
        raw_proposed_calls=21.2,
        safety_margin=0.85,
        latency_factor=0.75,
        abandonment_factor=0.90,
        sample_confidence_factor=0.80,
        unclamped_proposed_calls=9.73,
        clamped_proposed_calls=9,
    )
    explanation = PacingExplainer.explain_breakdown(
        breakdown=breakdown,
        ewma_answer_rate=0.25,
        ewma_talk_time=120.0,
    )

    # Check exact mathematical tracing
    comp = explanation["components"]
    assert comp["expected_freed_agents"] == 2.5
    assert comp["total_expected_capacity"] == 6.5
    assert comp["pending_answers_in_flight"] == 1.2
    assert comp["net_available_capacity"] == 5.3
    assert comp["safety_margin"] == 0.85
    assert comp["latency_factor"] == 0.75
    assert comp["abandonment_factor"] == 0.90
    assert comp["sample_confidence_factor"] == 0.80
    assert comp["clamped_proposed_calls"] == 9
    assert explanation["proposed_calls"] == 9

    # Determinism: identical inputs produce identical output
    explanation_2 = PacingExplainer.explain_breakdown(
        breakdown=breakdown,
        ewma_answer_rate=0.25,
        ewma_talk_time=120.0,
    )
    assert explanation == explanation_2


def test_safety_explainer_accurately_reflects_persisted_decision():
    res_approve = SafetyDecisionResult(
        campaign_id=1,
        pacing_cycle_id="cycle_001",
        requested_calls=5,
        approved_calls=5,
        decision=SafetyDecisionType.APPROVE,
        reason="Capacity verified",
        reason_code="APPROVE",
        metrics_snapshot={"available_agents": 8},
    )
    exp_app = SafetyExplainer.explain_decision(res_approve)
    assert exp_app["decision"] == "APPROVE"
    assert exp_app["requested_calls"] == 5
    assert exp_app["approved_calls"] == 5
    assert exp_app["is_authorized"] is True
    assert "Full proposal approved" in exp_app["narrative"]

    res_reduce = SafetyDecisionResult(
        campaign_id=1,
        pacing_cycle_id="cycle_002",
        requested_calls=8,
        approved_calls=3,
        decision=SafetyDecisionType.REDUCE,
        reason="Overdial ceiling clamp",
        reason_code="REDUCE",
        metrics_snapshot={"available_agents": 3},
    )
    exp_red = SafetyExplainer.explain_decision(res_reduce)
    assert exp_red["decision"] == "REDUCE"
    assert exp_red["approved_calls"] == 3
    assert "reduced from 8 to 3" in exp_red["narrative"]

    res_reject = SafetyDecisionResult(
        campaign_id=1,
        pacing_cycle_id="cycle_003",
        requested_calls=5,
        approved_calls=0,
        decision=SafetyDecisionType.REJECT,
        reason="Circuit breaker OPEN",
        reason_code="REJECT_CIRCUIT_OPEN",
        metrics_snapshot={"circuit_state": "OPEN"},
    )
    exp_rej = SafetyExplainer.explain_decision(res_reject)
    assert exp_rej["decision"] == "REJECT"
    assert exp_rej["approved_calls"] == 0
    assert exp_rej["is_authorized"] is False
    assert "Circuit breaker OPEN" in exp_rej["narrative"]


def test_provider_explainer_reflects_telemetry():
    stats = ProviderStatsSnapshot(
        provider_name="mock_b",
        latency_ms=450.0,
        error_rate=0.15,
        circuit_state="OPEN",
        consecutive_failures=5,
        timeout_count=2,
        open_transitions_count=1,
    )
    exp = ProviderExplainer.explain_provider_health(stats)
    assert exp["is_healthy"] is False
    assert exp["circuit_state"] == "OPEN"
    assert exp["latency_ms"] == 450.0
    assert exp["error_rate"] == 0.15
    assert len(exp["identified_issues"]) >= 3


def test_reconciliation_explainer_identifies_missing_evidence():
    case = UnresolvedCaseSnapshot(
        call_id=202,
        provider_name="mock_a",
        call_status="RECONCILIATION_ESCALATED",
        agent_id=10,
        agent_status="AGENT_OCCUPANCY_UNKNOWN",
        borrower_id=50,
        borrower_status="UNDER_RECONCILIATION",
        age_seconds=180.0,
        failure_reason="CONTRADICTORY_ANSWERED_EVIDENCE_AFTER_AMBIGUOUS_COMPLETION",
        is_escalated=True,
    )
    exp = ReconciliationExplainer.explain_unresolved_case(case)
    assert exp["call_id"] == 202
    assert exp["is_escalated"] is True
    assert len(exp["missing_evidence"]) >= 1
    # Check that recommendation is an advisory step, NOT an executed action
    assert "Authoritative human review required" in exp["recommended_investigation_step"]
    assert "executed" not in exp["narrative"].lower()
