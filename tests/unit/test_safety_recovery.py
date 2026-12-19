"""Unit tests for SafetyRecoveryTracker verifying 15-sample 1-Hz recovery mechanics."""
import concurrent.futures
import threading
import time
import pytest

from smartdialer.application.safety.recovery import SafetyRecoveryTracker


def test_fourteen_samples_do_not_recover():
    """14 consecutive healthy samples leave is_recovered False."""
    tracker = SafetyRecoveryTracker(required_healthy_samples=15)
    t = 1000.0

    for i in range(14):
        count, recovered = tracker.record_sample(
            campaign_id=1,
            is_valid=True,
            is_healthy=True,
            now_monotonic=t,
        )
        t += 1.0
        assert count == i + 1
        assert not recovered

    assert not tracker.get_status(campaign_id=1)[1]


def test_fifteen_consecutive_healthy_samples_recovers():
    """15 consecutive healthy samples at 1 Hz triggers is_recovered = True."""
    tracker = SafetyRecoveryTracker(required_healthy_samples=15)
    t = 1000.0

    for i in range(15):
        count, recovered = tracker.record_sample(
            campaign_id=1,
            is_valid=True,
            is_healthy=True,
            now_monotonic=t,
        )
        t += 1.0

    assert count == 15
    assert recovered
    assert tracker.get_status(campaign_id=1)[1]


def test_invalid_sample_does_not_count_and_does_not_reset():
    """Invalid/stale sample does NOT increment count and does NOT reset progress."""
    tracker = SafetyRecoveryTracker(required_healthy_samples=15)
    t = 1000.0

    # 5 healthy samples
    for i in range(5):
        tracker.record_sample(campaign_id=1, is_valid=True, is_healthy=True, now_monotonic=t)
        t += 1.0

    assert tracker.get_status(campaign_id=1)[0] == 5

    # 1 invalid sample (stale telemetry)
    count, recovered = tracker.record_sample(
        campaign_id=1,
        is_valid=False,
        is_healthy=False,
        now_monotonic=t,
    )
    t += 1.0

    # Count remains 5 (not incremented, not reset)
    assert count == 5
    assert not recovered


def test_unhealthy_sample_resets_recovery_progress():
    """An unhealthy sample immediately resets consecutive healthy samples to 0."""
    tracker = SafetyRecoveryTracker(required_healthy_samples=15)
    t = 1000.0

    # 10 healthy samples
    for i in range(10):
        tracker.record_sample(campaign_id=1, is_valid=True, is_healthy=True, now_monotonic=t)
        t += 1.0

    assert tracker.get_status(campaign_id=1)[0] == 10

    # 1 unhealthy sample (e.g. carrier circuit tripped)
    count, recovered = tracker.record_sample(
        campaign_id=1,
        is_valid=True,
        is_healthy=False,
        now_monotonic=t,
    )
    t += 1.0

    assert count == 0
    assert not recovered
    assert tracker.get_status(campaign_id=1)[0] == 0


def test_one_hertz_sampling_interval_policy():
    """Samples arriving within < 1.0s of previous sample are ignored."""
    tracker = SafetyRecoveryTracker(required_healthy_samples=15, min_interval_seconds=1.0)
    t = 1000.0

    # Sample 1 at t=1000.0
    count, _ = tracker.record_sample(campaign_id=1, is_valid=True, is_healthy=True, now_monotonic=t)
    assert count == 1

    # Sample 2 at t=1000.2 (only 0.2s elapsed -> ignored)
    count, _ = tracker.record_sample(campaign_id=1, is_valid=True, is_healthy=True, now_monotonic=t + 0.2)
    assert count == 1

    # Sample 3 at t=1000.8 (only 0.8s elapsed -> ignored)
    count, _ = tracker.record_sample(campaign_id=1, is_valid=True, is_healthy=True, now_monotonic=t + 0.8)
    assert count == 1

    # Sample 4 at t=1001.1 (1.1s elapsed -> accepted)
    count, _ = tracker.record_sample(campaign_id=1, is_valid=True, is_healthy=True, now_monotonic=t + 1.1)
    assert count == 2


def test_concurrent_evaluations_do_not_double_count_same_sample():
    """Concurrent threads attempting to record at the exact same timestamp count only once."""
    tracker = SafetyRecoveryTracker(required_healthy_samples=15, min_interval_seconds=1.0)
    t_fixed = 5000.0

    def attempt_sample():
        return tracker.record_sample(campaign_id=1, is_valid=True, is_healthy=True, now_monotonic=t_fixed)

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
        results = list(executor.map(lambda _: attempt_sample(), range(20)))

    # Across 20 concurrent threads at the exact same timestamp, only 1 sample could be registered
    counts = [r[0] for r in results]
    assert max(counts) == 1
    assert tracker.get_status(campaign_id=1)[0] == 1
