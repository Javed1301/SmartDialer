"""Adversarial and Edge-Case Tests for Milestone 4 (Pacing & Safety Controller)."""
import concurrent.futures
from datetime import datetime, timezone, timedelta
import math
import pytest

from smartdialer.application.pacing.engine import PredictivePacingEngine
from smartdialer.application.pacing.models import PacingTelemetry, PacingCalculationBreakdown, PacingProposal
from smartdialer.application.safety.controller import SafetyController
from smartdialer.application.safety.models import AuthoritativeCampaignState
from smartdialer.application.safety.recovery import SafetyRecoveryTracker
from smartdialer.domain.enums import SafetyDecisionType


# ==============================================================================
# Area 1: Turnover Formula Correctness & Boundary Edge Cases
# ==============================================================================

def test_turnover_freed_agents_bounded_by_connected_agents():
    """
    Physical Invariant: During T_ring, expected freed agents can NEVER exceed Ac.
    Even with tiny talk times (e.g. 2 seconds) and large ring times (25s),
    raw_freed = 5 * (25/2) * 0.75 = 46.875, but must be clamped to 5.0.
    """
    engine = PredictivePacingEngine()
    telemetry = PacingTelemetry(
        campaign_id=1,
        available_agents=2,
        connected_agents=5,
        ringing_calls=0,
        ewma_answer_rate=0.50,
        ewma_talk_time_sec=2.0, # Very short talk time
        ring_time_sec=25.0,
        campaign_max_concurrent=100,
    )
    proposal = engine.calculate_proposal(telemetry)

    # Expected freed cannot exceed connected_agents (5)
    assert proposal.breakdown.expected_freed_agents <= 5.0
    assert proposal.breakdown.expected_freed_agents == 5.0


def test_turnover_zero_ringing_duration():
    """When ring time is 0 (immediate answer), expected freed agents during ringing is 0."""
    engine = PredictivePacingEngine()
    telemetry = PacingTelemetry(
        campaign_id=1,
        available_agents=5,
        connected_agents=10,
        ringing_calls=0,
        ewma_answer_rate=0.50,
        ewma_talk_time_sec=90.0,
        ring_time_sec=0.0, # Explicit 0 second ring
        campaign_max_concurrent=100,
    )
    proposal = engine.calculate_proposal(telemetry)

    assert proposal.breakdown.expected_freed_agents == 0.0
    assert proposal.breakdown.total_expected_capacity == 5.0


def test_turnover_extreme_answer_rate_pure_progressive_pacing():
    """When answer rate is 1.0 (100%), pacing throttles to 1:1 capacity."""
    engine = PredictivePacingEngine()
    telemetry = PacingTelemetry(
        campaign_id=1,
        available_agents=5,
        connected_agents=0,
        ringing_calls=0,
        ewma_answer_rate=1.0, # 100% answer rate
        campaign_max_concurrent=100,
        sample_count=200, # C_sample = 0.98
    )
    proposal = engine.calculate_proposal(telemetry)

    # Net capacity = 5.0 / 1.0 = 5.0 raw.
    # 5.0 * 0.85 * 1.0 * 0.90 * 0.98 = 3.748 -> floor 3 calls.
    assert proposal.proposed_calls == 3


# ==============================================================================
# Area 2: Availability-Drop Baseline Tracking & Drift Protection
# ==============================================================================

def test_baseline_does_not_drift_downward_on_agent_drop():
    """
    Verify that when agents drop, the baseline does NOT drift downward,
    ensuring that a sudden drop is accurately detected.
    """
    controller = SafetyController()
    campaign_id = 42

    # Initial state: 10 available agents. Baseline establishes at 10.
    b1 = controller.get_or_initialize_baseline(campaign_id, current_available=10)
    assert b1 == 10

    # 3 agents disconnect -> 7 available agents (30% drop).
    # Baseline must remain 10, not drift down to 7!
    b2 = controller.get_or_initialize_baseline(campaign_id, current_available=7)
    assert b2 == 10

    # Safety evaluation with baseline=10 and current=7 must compute 30% drop and REJECT
    proposal = PacingProposal.create_conservative(campaign_id=campaign_id, reason="test")
    state = AuthoritativeCampaignState(
        campaign_id=campaign_id,
        campaign_status="ACTIVE",
        max_concurrent_calls=50,
        available_agents=7,
        baseline_available_agents=b2, # 10
    )
    result = controller.evaluate(proposal, state)

    assert result.decision == SafetyDecisionType.REJECT
    assert result.reason_code == "EMERGENCY_AGENT_DROP"
    assert result.approved_calls == 0


def test_baseline_ratchets_up_when_new_agents_join():
    """When new agents log in, baseline increases to prevent false drop alerts."""
    controller = SafetyController()
    campaign_id = 99

    # Initial: 10 agents
    b1 = controller.get_or_initialize_baseline(campaign_id, current_available=10)
    assert b1 == 10

    # 5 new agents log in -> 15 available
    b2 = controller.get_or_initialize_baseline(campaign_id, current_available=15)
    assert b2 == 15 # Ratcheted up to 15


def test_concurrent_baseline_reads_and_updates_are_thread_safe():
    """Concurrent threads updating baseline for same campaign do not corrupt state."""
    controller = SafetyController()
    campaign_id = 100

    def worker(agent_count: int):
        return controller.get_or_initialize_baseline(campaign_id, agent_count)

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        counts = [5, 10, 8, 20, 15, 12, 25, 18]
        results = list(executor.map(worker, counts))

    # Final baseline must be the max observed (25)
    final_b = controller.get_or_initialize_baseline(campaign_id, 10)
    assert final_b == 25


# ==============================================================================
# Area 3: HALF_OPEN Provider Behavior
# ==============================================================================

def test_half_open_strictly_caps_large_proposals_to_one_canary():
    """
    Even if pacing engine recklessly proposes 100 calls, HALF_OPEN carrier state
    strictly clamps authorization to at most 1 canary probe call under PROGRESSIVE_FALLBACK.
    """
    controller = SafetyController()
    breakdown = PacingCalculationBreakdown(0, 0, 0, 0, 0, 0.85, 1, 1, 0.9, 100, 100)
    proposal = PacingProposal(
        cycle_id="c1", campaign_id=1, proposed_calls=100,
        estimated_answer_count=20, estimated_available_capacity=10,
        estimated_utilization=1.0, answer_rate_estimate=0.2,
        limiting_factors=[], explanation="test", breakdown=breakdown,
        telemetry_snapshot={},
    )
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
    assert result.approved_calls == 1 # Capped to 1
    assert result.reason_code == "PROVIDER_CIRCUIT_HALF_OPEN"


# ==============================================================================
# Area 4: Recovery Sampling Correctness & Missing Interval Protection
# ==============================================================================

def test_recovery_missing_interval_breaks_continuity():
    """
    A gap > max_interval_seconds (e.g. 3.0s in 1 Hz stream) breaks observation continuity.
    Sample count must reset rather than accumulating across arbitrary gaps.
    """
    tracker = SafetyRecoveryTracker(required_healthy_samples=15, min_interval_seconds=1.0, max_interval_seconds=3.0)
    t = 1000.0

    # 10 healthy samples at 1 Hz
    for i in range(10):
        tracker.record_sample(campaign_id=1, is_valid=True, is_healthy=True, now_monotonic=t)
        t += 1.0

    assert tracker.get_status(campaign_id=1)[0] == 10

    # 60 second gap (telemetry stall or missing stream)
    t += 60.0

    # Next sample arrives after gap: continuity was broken, sequence starts over at 1
    count, recovered = tracker.record_sample(campaign_id=1, is_valid=True, is_healthy=True, now_monotonic=t)
    assert count == 1
    assert not recovered


def test_recovery_out_of_order_samples_rejected():
    """Out-of-order timestamps (t < last_t) are rejected without modifying state."""
    tracker = SafetyRecoveryTracker(required_healthy_samples=15)
    t = 1000.0

    tracker.record_sample(campaign_id=1, is_valid=True, is_healthy=True, now_monotonic=t)
    assert tracker.get_status(campaign_id=1)[0] == 1

    # Out-of-order timestamp arriving with t=950.0
    count, _ = tracker.record_sample(campaign_id=1, is_valid=True, is_healthy=True, now_monotonic=t - 50.0)
    assert count == 1 # Rejected, count unchanged


# ==============================================================================
# Area 5: Hard Overdial Ceiling with In-Flight Initiated Calls
# ==============================================================================

def test_overdial_ceiling_includes_initiated_calls():
    """
    In-flight initiated calls (C_init) plus ringing calls (Cr) must be subtracted
    from the 3.0x ceiling to protect agent occupancy.
    """
    controller = SafetyController()
    breakdown = PacingCalculationBreakdown(0, 0, 0, 0, 0, 0.85, 1, 1, 0.9, 10, 10)
    proposal = PacingProposal(
        cycle_id="c1", campaign_id=1, proposed_calls=10,
        estimated_answer_count=2, estimated_available_capacity=5,
        estimated_utilization=0.5, answer_rate_estimate=0.2,
        limiting_factors=[], explanation="test", breakdown=breakdown,
        telemetry_snapshot={},
    )

    # 3 available agents -> 3 * 3.0 = 9 max in-flight calls allowed.
    # Suppose 4 ringing calls AND 4 initiated calls = 8 in-flight calls already!
    # Max remaining allowed = 9 - 8 = 1 call.
    state = AuthoritativeCampaignState(
        campaign_id=1,
        campaign_status="ACTIVE",
        max_concurrent_calls=50,
        available_agents=3,
        baseline_available_agents=3,
        ringing_calls=4,
        initiated_calls=4,
    )
    result = controller.evaluate(proposal, state)

    assert result.decision == SafetyDecisionType.REDUCE
    assert result.approved_calls == 1 # Clamped to remaining 1 slot (9 - 8)


# ==============================================================================
# Area 6: Safety Decision Freshness & Expiration
# ==============================================================================

def test_safety_decision_expires_after_authorization_window():
    """An authorization token expires after 5 seconds and cannot be reused indefinitely."""
    controller = SafetyController()
    breakdown = PacingCalculationBreakdown(0, 0, 0, 0, 0, 0.85, 1, 1, 0.9, 5, 5)
    proposal = PacingProposal(
        cycle_id="c1", campaign_id=1, proposed_calls=5,
        estimated_answer_count=1, estimated_available_capacity=5,
        estimated_utilization=0.5, answer_rate_estimate=0.2,
        limiting_factors=[], explanation="test", breakdown=breakdown,
        telemetry_snapshot={},
    )
    state = AuthoritativeCampaignState(
        campaign_id=1,
        campaign_status="ACTIVE",
        max_concurrent_calls=50,
        available_agents=5,
        baseline_available_agents=5,
    )
    result = controller.evaluate(proposal, state)

    # Fresh decision is authorized
    assert result.is_authorized
    assert not result.is_expired()

    # 6 seconds in the future
    future_time = datetime.now(timezone.utc) + timedelta(seconds=6)
    assert result.is_expired(now=future_time)
    # is_authorized property returns False when expired
    assert not (result.approved_calls > 0 and not result.is_expired(now=future_time))
