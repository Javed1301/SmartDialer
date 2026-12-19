"""Unit tests for EWMA estimators covering smoothing, edge cases, and campaign isolation."""
import pytest
from smartdialer.application.pacing.ewma import (
    EWMAEstimator,
    CampaignEWMATracker,
    EWMARegistry,
)


def test_ewma_first_observation_establishes_baseline():
    """First observation sets the value directly without prior distortion when uninitialized."""
    estimator = EWMAEstimator(alpha=0.3, initial_value=None)
    assert estimator.value is None
    assert estimator.sample_count == 0

    val = estimator.update(0.40)
    assert val == 0.40
    assert estimator.value == 0.40
    assert estimator.sample_count == 1


def test_ewma_subsequent_update_matches_formula():
    """Subsequent updates strictly follow V^(t) = alpha * V_obs + (1 - alpha) * V^(t-1)."""
    estimator = EWMAEstimator(alpha=0.3, initial_value=0.20)
    assert estimator.value == 0.20

    # Observation 1.0 (call answered)
    # Expected: 0.3 * 1.0 + 0.7 * 0.20 = 0.30 + 0.14 = 0.44
    val1 = estimator.update(1.0)
    assert pytest.approx(val1, abs=1e-5) == 0.44
    assert estimator.sample_count == 1

    # Observation 0.0 (call unanswered)
    # Expected: 0.3 * 0.0 + 0.7 * 0.44 = 0.308
    val2 = estimator.update(0.0)
    assert pytest.approx(val2, abs=1e-5) == 0.308
    assert estimator.sample_count == 2


def test_ewma_alpha_boundaries():
    """Alpha must strictly be in (0.0, 1.0]."""
    # Valid boundaries
    e1 = EWMAEstimator(alpha=1.0)
    assert e1.alpha == 1.0
    e2 = EWMAEstimator(alpha=0.01)
    assert e2.alpha == 0.01

    # Invalid boundaries
    with pytest.raises(ValueError, match="Alpha must be in"):
        EWMAEstimator(alpha=0.0)

    with pytest.raises(ValueError, match="Alpha must be in"):
        EWMAEstimator(alpha=-0.5)

    with pytest.raises(ValueError, match="Alpha must be in"):
        EWMAEstimator(alpha=1.1)


def test_ewma_missing_observations_rejected():
    """Missing observations (None, NaN, Inf) must be rejected and never treated as zero."""
    estimator = EWMAEstimator(alpha=0.3, initial_value=0.25)

    with pytest.raises(ValueError, match="Observation cannot be None"):
        estimator.update(None)  # type: ignore

    with pytest.raises(ValueError, match="Invalid observation value"):
        estimator.update(float("nan"))

    with pytest.raises(ValueError, match="Invalid observation value"):
        estimator.update(float("inf"))

    # Estimator value remains unchanged
    assert estimator.value == 0.25
    assert estimator.sample_count == 0


def test_ewma_insufficient_samples_flag():
    """is_warmed_up remains False until min_samples is satisfied."""
    estimator = EWMAEstimator(alpha=0.3, initial_value=0.20, min_samples=3)
    assert not estimator.is_warmed_up

    estimator.update(0.5)
    assert not estimator.is_warmed_up
    estimator.update(0.6)
    assert not estimator.is_warmed_up
    estimator.update(0.4)
    assert estimator.is_warmed_up
    assert estimator.sample_count == 3


def test_ewma_duplicate_observation_protection():
    """Repeated updates with the same observation_id are ignored."""
    estimator = EWMAEstimator(alpha=0.3, initial_value=0.20)

    val1 = estimator.update(1.0, observation_id="call_101")
    assert pytest.approx(val1, abs=1e-5) == 0.44
    assert estimator.sample_count == 1

    # Duplicate call_101
    val2 = estimator.update(1.0, observation_id="call_101")
    assert val2 == val1
    assert estimator.sample_count == 1  # Not incremented


def test_campaign_isolation_in_registry():
    """EWMARegistry guarantees independent estimators per campaign."""
    registry = EWMARegistry(default_alpha=0.3)
    t1 = registry.get_tracker(campaign_id=1, default_answer_rate=0.20)
    t2 = registry.get_tracker(campaign_id=2, default_answer_rate=0.50)

    t1.record_call_outcome(answered=True, talk_time_seconds=90.0, call_id="c1")
    assert t1.answer_rate > 0.20
    assert t1.sample_count == 1

    # Campaign 2 is completely unimpacted
    assert t2.answer_rate == 0.50
    assert t2.sample_count == 0
