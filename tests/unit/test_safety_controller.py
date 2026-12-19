"""Unit tests for the Independent Safety Controller evaluating boundaries, rules, and decisions."""
import pytest
from datetime import datetime, timezone

from smartdialer.application.pacing.models import PacingProposal, PacingCalculationBreakdown
from smartdialer.application.safety.controller import SafetyController
from smartdialer.application.safety.models import AuthoritativeCampaignState
from smartdialer.domain.enums import SafetyDecisionType


def make_dummy_proposal(proposed_calls: int = 10, campaign_id: int = 1) -> PacingProposal:
    """Helper to construct dummy PacingProposal."""
    breakdown = PacingCalculationBreakdown(
        expected_freed_agents=2.0,
        total_expected_capacity=12.0,
        pending_answers_in_flight=1.0,
        net_available_capacity=11.0,
        raw_proposed_calls=22.0,
        safety_margin=0.85,
        latency_factor=1.0,
        abandonment_factor=0.90,
        sample_confidence_factor=0.90,
        unclamped_proposed_calls=float(proposed_calls),
        clamped_proposed_calls=proposed_calls,
    )
    return PacingProposal(
        cycle_id="cycle_test_123",
        campaign_id=campaign_id,
        proposed_calls=proposed_calls,
        estimated_answer_count=float(proposed_calls) * 0.2,
        estimated_available_capacity=11.0,
        estimated_utilization=0.85,
        answer_rate_estimate=0.20,
        limiting_factors=[],
        explanation="Test proposal",
        breakdown=breakdown,
        telemetry_snapshot={"available_agents": 10},
    )


def test_availability_drop_boundary_14_99_percent():
    """Drop < 15% (14.99% drop): predictive dialing allowed (APPROVE)."""
    controller = SafetyController()
    proposal = make_dummy_proposal(proposed_calls=5)

    # Baseline = 10000, Current Available = 8501 -> Drop = 1499 / 10000 = 14.99%
    state = AuthoritativeCampaignState(
        campaign_id=1,
        campaign_status="ACTIVE",
        max_concurrent_calls=100,
        available_agents=8501,
        baseline_available_agents=10000,
        ringing_calls=0,
        connected_agents=0,
    )
    result = controller.evaluate(proposal, state)

    assert result.decision == SafetyDecisionType.APPROVE
    assert result.approved_calls == 5
    assert result.reason_code == "ALL_SAFETY_CHECKS_PASSED"


def test_availability_drop_boundary_15_00_percent():
    """Drop == 15.00%: triggers PROGRESSIVE_FALLBACK capped by available agents."""
    controller = SafetyController()
    proposal = make_dummy_proposal(proposed_calls=10)

    # Baseline = 100, Current Available = 85 -> Drop = 15.00%
    state = AuthoritativeCampaignState(
        campaign_id=1,
        campaign_status="ACTIVE",
        max_concurrent_calls=100,
        available_agents=85,
        baseline_available_agents=100,
        ringing_calls=0,
    )
    result = controller.evaluate(proposal, state)

    assert result.decision == SafetyDecisionType.PROGRESSIVE_FALLBACK
    assert result.approved_calls == 10
    assert result.reason_code == "AGENT_DROP_FALLBACK"


def test_availability_drop_boundary_29_99_percent():
    """Drop < 30% (29.99% drop): stays in PROGRESSIVE_FALLBACK."""
    controller = SafetyController()
    proposal = make_dummy_proposal(proposed_calls=5)

    # Baseline = 10000, Current Available = 7001 -> Drop = 2999 / 10000 = 29.99%
    state = AuthoritativeCampaignState(
        campaign_id=1,
        campaign_status="ACTIVE",
        max_concurrent_calls=100,
        available_agents=7001,
        baseline_available_agents=10000,
        ringing_calls=0,
    )
    result = controller.evaluate(proposal, state)

    assert result.decision == SafetyDecisionType.PROGRESSIVE_FALLBACK
    assert result.approved_calls == 5
    assert result.reason_code == "AGENT_DROP_FALLBACK"


def test_availability_drop_boundary_30_00_percent():
    """Drop >= 30.00%: emergency REJECT (0 calls authorized)."""
    controller = SafetyController()
    proposal = make_dummy_proposal(proposed_calls=10)

    # Baseline = 100, Current Available = 70 -> Drop = 30.00%
    state = AuthoritativeCampaignState(
        campaign_id=1,
        campaign_status="ACTIVE",
        max_concurrent_calls=100,
        available_agents=70,
        baseline_available_agents=100,
        ringing_calls=0,
    )
    result = controller.evaluate(proposal, state)

    assert result.decision == SafetyDecisionType.REJECT
    assert result.approved_calls == 0
    assert result.reason_code == "EMERGENCY_AGENT_DROP"


def test_zero_available_agents_rejects_dialing():
    """Zero available agents halts all dialing immediately."""
    controller = SafetyController()
    proposal = make_dummy_proposal(proposed_calls=5)

    state = AuthoritativeCampaignState(
        campaign_id=1,
        campaign_status="ACTIVE",
        max_concurrent_calls=100,
        available_agents=0,
        baseline_available_agents=10,
        ringing_calls=0,
    )
    result = controller.evaluate(proposal, state)

    assert result.decision == SafetyDecisionType.REJECT
    assert result.approved_calls == 0
    assert result.reason_code == "ZERO_AVAILABLE_AGENTS"


def test_provider_circuit_open_rejects():
    """Provider circuit OPEN triggers immediate REJECT (0 calls)."""
    controller = SafetyController()
    proposal = make_dummy_proposal(proposed_calls=10)

    state = AuthoritativeCampaignState(
        campaign_id=1,
        campaign_status="ACTIVE",
        max_concurrent_calls=100,
        available_agents=10,
        baseline_available_agents=10,
        provider_circuit_state="OPEN",
    )
    result = controller.evaluate(proposal, state)

    assert result.decision == SafetyDecisionType.REJECT
    assert result.approved_calls == 0
    assert result.reason_code == "PROVIDER_CIRCUIT_OPEN"


def test_provider_circuit_half_open_limits_to_single_canary():
    """Provider circuit HALF_OPEN suspends predictive mode and caps to 1 canary probe."""
    controller = SafetyController()
    proposal = make_dummy_proposal(proposed_calls=10)

    state = AuthoritativeCampaignState(
        campaign_id=1,
        campaign_status="ACTIVE",
        max_concurrent_calls=100,
        available_agents=10,
        baseline_available_agents=10,
        provider_circuit_state="HALF_OPEN",
    )
    result = controller.evaluate(proposal, state)

    assert result.decision == SafetyDecisionType.PROGRESSIVE_FALLBACK
    assert result.approved_calls == 1 # Single canary probe
    assert result.reason_code == "PROVIDER_CIRCUIT_HALF_OPEN"


def test_reckless_proposal_reduced_to_hard_overdial_ceiling():
    """Proposal exceeding 3x available agents cap is clamped to REDUCE."""
    controller = SafetyController()
    # Pacing proposes 100 calls with only 10 available agents (Overdial cap: 10 * 3 = 30)
    proposal = make_dummy_proposal(proposed_calls=100)

    state = AuthoritativeCampaignState(
        campaign_id=1,
        campaign_status="ACTIVE",
        max_concurrent_calls=100,
        available_agents=10,
        baseline_available_agents=10,
        ringing_calls=0,
    )
    result = controller.evaluate(proposal, state)

    assert result.decision == SafetyDecisionType.REDUCE
    assert result.approved_calls == 30 # Clamped to 10 * 3.0
    assert result.reason_code == "OVERDIAL_SAFETY_CAP"


def test_campaign_paused_rejects_dialing():
    """Non-active campaign halts dialing."""
    controller = SafetyController()
    proposal = make_dummy_proposal(proposed_calls=5)

    state = AuthoritativeCampaignState(
        campaign_id=1,
        campaign_status="PAUSED",
        max_concurrent_calls=100,
        available_agents=10,
        baseline_available_agents=10,
    )
    result = controller.evaluate(proposal, state)

    assert result.decision == SafetyDecisionType.REJECT
    assert result.approved_calls == 0
    assert result.reason_code == "CAMPAIGN_NOT_ACTIVE"


def test_campaign_concurrency_headroom_exhausted():
    """When ringing + connected equals max concurrency, REJECT with 0 calls."""
    controller = SafetyController()
    proposal = make_dummy_proposal(proposed_calls=5)

    state = AuthoritativeCampaignState(
        campaign_id=1,
        campaign_status="ACTIVE",
        max_concurrent_calls=10,
        available_agents=5,
        baseline_available_agents=5,
        connected_agents=7,
        ringing_calls=3, # 7 + 3 = 10 (concurrency limit reached)
    )
    result = controller.evaluate(proposal, state)

    assert result.decision == SafetyDecisionType.REJECT
    assert result.approved_calls == 0
    assert result.reason_code == "HEADROOM_EXHAUSTED"


def test_progressive_fallback_caps_to_available_agents():
    """Under progressive fallback, approved calls can never exceed available agents (1:1 constraint)."""
    controller = SafetyController()
    # Pacing proposed 15 calls, but only 3 available agents under fallback
    proposal = make_dummy_proposal(proposed_calls=15)

    # Carrier error rate = 20% > 15% threshold triggers PROGRESSIVE_FALLBACK
    state = AuthoritativeCampaignState(
        campaign_id=1,
        campaign_status="ACTIVE",
        max_concurrent_calls=50,
        available_agents=3,
        baseline_available_agents=3, # 0% drop
        provider_error_rate=0.20,
    )
    result = controller.evaluate(proposal, state)

    assert result.decision == SafetyDecisionType.PROGRESSIVE_FALLBACK
    assert result.approved_calls == 3 # Capped to available_agents 3 (not 15)
