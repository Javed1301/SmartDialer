"""Unit tests for PredictivePacingEngine verifying mathematical formulations and scenarios."""
import pytest

from smartdialer.application.pacing.engine import PredictivePacingEngine
from smartdialer.application.pacing.models import PacingTelemetry


def test_scenario_a_low_answer_long_talk():
    """
    Scenario A from PREDICTIVE_PACING.md:
    Inputs: Aa=10, Ac=20, Cr=5, R_ans=0.20, T_talk=120s, T_ring=25s.
    Expected: Raw: 60.625, Margin: 0.85, Abandon: 0.90, Conf: 0.90, Lat: 1.0 -> 41 calls.
    """
    engine = PredictivePacingEngine()
    telemetry = PacingTelemetry(
        campaign_id=1,
        available_agents=10,
        connected_agents=20,
        ringing_calls=5,
        ewma_answer_rate=0.20,
        ewma_talk_time_sec=120.0,
        ring_time_sec=25.0,
        provider_latency_ms=100.0,
        sample_count=50,
        target_abandonment_rate=0.03,
        campaign_max_concurrent=100,
    )
    proposal = engine.calculate_proposal(telemetry)

    assert proposal.proposed_calls == 41
    assert proposal.breakdown.expected_freed_agents == 3.125
    assert proposal.breakdown.total_expected_capacity == 13.125
    assert proposal.breakdown.pending_answers_in_flight == 1.0
    assert proposal.breakdown.net_available_capacity == 12.125
    assert pytest.approx(proposal.breakdown.raw_proposed_calls, abs=1e-3) == 60.625


def test_scenario_b_medium_answer_moderate_talk():
    """
    Scenario B from PREDICTIVE_PACING.md:
    Inputs: Aa=10, Ac=20, Cr=5, R_ans=0.50, T_talk=90s.
    Expected: Raw: 23.333, Final: 16 calls.
    """
    engine = PredictivePacingEngine()
    telemetry = PacingTelemetry(
        campaign_id=1,
        available_agents=10,
        connected_agents=20,
        ringing_calls=5,
        ewma_answer_rate=0.50,
        ewma_talk_time_sec=90.0,
        ring_time_sec=25.0,
        provider_latency_ms=100.0,
        sample_count=50,
        target_abandonment_rate=0.03,
        campaign_max_concurrent=100,
    )
    proposal = engine.calculate_proposal(telemetry)

    assert proposal.proposed_calls == 16
    assert pytest.approx(proposal.breakdown.expected_freed_agents, abs=1e-2) == 4.17
    assert pytest.approx(proposal.breakdown.raw_proposed_calls, abs=1e-2) == 23.33


def test_scenario_c_high_answer_very_long_talk():
    """
    Scenario C from PREDICTIVE_PACING.md:
    Inputs: Aa=5, Ac=30, Cr=4, R_ans=0.70, T_talk=180s.
    Expected: Raw: 7.607, Final: 5 calls.
    """
    engine = PredictivePacingEngine()
    telemetry = PacingTelemetry(
        campaign_id=1,
        available_agents=5,
        connected_agents=30,
        ringing_calls=4,
        ewma_answer_rate=0.70,
        ewma_talk_time_sec=180.0,
        ring_time_sec=25.0,
        provider_latency_ms=100.0,
        sample_count=50,
        target_abandonment_rate=0.03,
        campaign_max_concurrent=100,
    )
    proposal = engine.calculate_proposal(telemetry)

    assert proposal.proposed_calls == 5
    assert proposal.breakdown.expected_freed_agents == 3.125
    assert pytest.approx(proposal.breakdown.raw_proposed_calls, abs=1e-3) == 7.607


def test_scenario_d_dynamic_answer_surge_suppresses_dialing():
    """
    Scenario D: When answer rate surges (e.g. from 20% to 80%) with active ringing calls,
    pending answers in-flight exceed expected capacity, suppressing proposed calls to 0.
    """
    engine = PredictivePacingEngine()
    telemetry = PacingTelemetry(
        campaign_id=1,
        available_agents=2,
        connected_agents=5,
        ringing_calls=10, # 10 ringing calls * 0.80 answer rate = 8.0 pending answers!
        ewma_answer_rate=0.80, # Surged from 0.20
        ewma_talk_time_sec=120.0,
        ring_time_sec=25.0,
        provider_latency_ms=100.0,
        sample_count=50,
        target_abandonment_rate=0.03,
        campaign_max_concurrent=50,
    )
    proposal = engine.calculate_proposal(telemetry)

    # Total capacity = 2 + (5 * 25/120 * 0.75) = 2 + 0.78 = 2.78
    # Pending answers = 10 * 0.80 = 8.0
    # Net capacity = max(0, 2.78 - 8.0) = 0.0
    assert proposal.proposed_calls == 0
    assert proposal.breakdown.net_available_capacity == 0.0


def test_provider_setup_latency_degradation():
    """High provider latency throttles multiplier."""
    engine = PredictivePacingEngine()
    base_kwargs = dict(
        campaign_id=1,
        available_agents=10,
        connected_agents=20,
        ringing_calls=5,
        ewma_answer_rate=0.50,
        ewma_talk_time_sec=90.0,
        campaign_max_concurrent=100,
    )

    p_low = engine.calculate_proposal(PacingTelemetry(**base_kwargs, provider_latency_ms=200.0))
    p_med = engine.calculate_proposal(PacingTelemetry(**base_kwargs, provider_latency_ms=750.0))
    p_high = engine.calculate_proposal(PacingTelemetry(**base_kwargs, provider_latency_ms=1200.0))

    assert p_low.proposed_calls == 16
    assert p_med.proposed_calls == 12 # 75% latency factor
    assert p_high.proposed_calls == 8 # 50% latency factor


def test_provider_circuit_open_yields_zero_calls():
    """Circuit breaker OPEN or HALF_OPEN forces 0 calls."""
    engine = PredictivePacingEngine()
    telemetry_open = PacingTelemetry(
        campaign_id=1,
        available_agents=10,
        connected_agents=20,
        ringing_calls=5,
        circuit_state="OPEN",
    )
    p_open = engine.calculate_proposal(telemetry_open)
    assert p_open.proposed_calls == 0
    assert "CIRCUIT_OPEN" in p_open.limiting_factors

    telemetry_half = PacingTelemetry(
        campaign_id=1,
        available_agents=10,
        connected_agents=20,
        ringing_calls=5,
        circuit_state="HALF_OPEN",
    )
    p_half = engine.calculate_proposal(telemetry_half)
    assert p_half.proposed_calls == 0
    assert "CIRCUIT_HALF_OPEN" in p_half.limiting_factors


def test_zero_available_agents_yields_zero_calls():
    """Zero idle agents returns 0 calls."""
    engine = PredictivePacingEngine()
    telemetry = PacingTelemetry(
        campaign_id=1,
        available_agents=0,
        connected_agents=10,
        ringing_calls=0,
    )
    proposal = engine.calculate_proposal(telemetry)
    assert proposal.proposed_calls == 0
    assert "ZERO_AVAILABLE_AGENTS" in proposal.limiting_factors


def test_campaign_concurrency_limit_strictly_respected():
    """Proposed calls cannot exceed campaign max concurrent headroom."""
    engine = PredictivePacingEngine()
    telemetry = PacingTelemetry(
        campaign_id=1,
        available_agents=10,
        connected_agents=8,
        ringing_calls=1,
        campaign_max_concurrent=10, # Only 1 slot left (10 - 8 - 1 = 1)
        ewma_answer_rate=0.20,
    )
    proposal = engine.calculate_proposal(telemetry)
    assert proposal.proposed_calls == 1
    assert "CAMPAIGN_CONCURRENCY_LIMIT" in proposal.limiting_factors


def test_invalid_telemetry_returns_conservative_proposal():
    """Negative values or out-of-range rates return 0 calls without raising unhandled exceptions."""
    engine = PredictivePacingEngine()
    invalid_telemetry = PacingTelemetry(
        campaign_id=1,
        available_agents=-5, # Invalid
        connected_agents=10,
        ringing_calls=0,
        ewma_answer_rate=1.5, # Invalid
    )
    proposal = engine.calculate_proposal(invalid_telemetry)
    assert proposal.proposed_calls == 0
    assert "CONSERVATIVE_FALLBACK" in proposal.limiting_factors
