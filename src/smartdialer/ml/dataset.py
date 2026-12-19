"""Reproducible synthetic historical call dataset generator (explicitly labeled synthetic)."""
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

CAMPAIGN_SEGMENTS = (
    "early_delinquency",
    "mid_delinquency",
    "late_delinquency",
    "reminder",
)

PREV_OUTCOMES = (
    "NONE",
    "NO_ANSWER",
    "BUSY",
    "VOICEMAIL",
    "CALLBACK_REQUESTED",
    "ANSWERED_PTP",
)


def generate_synthetic_call_dataset(
    n_rows: int = 25000,
    seed: int = 42,
) -> pd.DataFrame:
    """
    Generate a reproducible synthetic call-attempt dataset ordered chronologically.

    IMPORTANT: All rows are synthetically generated for pipeline, calibration,
    and drift-monitoring verification — never real-world borrower performance data.
    """
    rng = np.random.default_rng(seed)

    base_time = datetime(2026, 9, 1, 8, 0, tzinfo=timezone.utc)
    minute_offsets = np.sort(rng.integers(0, 30 * 24 * 60, size=n_rows))
    timestamps = [base_time + timedelta(minutes=int(m)) for m in minute_offsets]

    hours = np.array([ts.hour for ts in timestamps], dtype=np.int32)
    days_of_week = np.array([ts.weekday() for ts in timestamps], dtype=np.int32)

    campaign_segment = rng.choice(CAMPAIGN_SEGMENTS, size=n_rows, p=[0.35, 0.25, 0.20, 0.20])
    attempt_count = rng.integers(1, 7, size=n_rows)

    prev_outcome = np.where(
        attempt_count == 1,
        "NONE",
        rng.choice(PREV_OUTCOMES[1:], size=n_rows, p=[0.42, 0.14, 0.22, 0.12, 0.10]),
    )

    hours_since_prev = np.where(
        attempt_count == 1,
        0.0,
        np.round(rng.exponential(scale=18.0, size=n_rows).clip(0.25, 168.0), 2),
    )

    prior_campaign_answer_rate = np.round(
        rng.beta(a=4.0, b=8.0, size=n_rows).clip(0.05, 0.85), 4
    )

    logit = np.full(n_rows, -0.95, dtype=np.float64)

    morning_peak = np.exp(-0.5 * ((hours - 10.5) / 2.0) ** 2)
    evening_peak = np.exp(-0.5 * ((hours - 18.0) / 2.0) ** 2)
    logit += 0.75 * morning_peak + 0.90 * evening_peak

    is_weekend = (days_of_week >= 5).astype(np.float64)
    logit += 0.22 * is_weekend

    seg_bias = {
        "reminder": 0.55,
        "early_delinquency": 0.20,
        "mid_delinquency": -0.20,
        "late_delinquency": -0.70,
    }
    for seg, bias in seg_bias.items():
        logit += np.where(campaign_segment == seg, bias, 0.0)

    logit -= 0.24 * (attempt_count - 1)
    logit += np.where(
        attempt_count > 1,
        0.25 * np.log1p(hours_since_prev) - 0.15 * (hours_since_prev < 2.0),
        0.0,
    )

    outcome_bias = {
        "NONE": 0.0,
        "NO_ANSWER": -0.35,
        "BUSY": 0.15,
        "VOICEMAIL": -0.20,
        "CALLBACK_REQUESTED": 0.95,
        "ANSWERED_PTP": 0.65,
    }
    for out, bias in outcome_bias.items():
        logit += np.where(prev_outcome == out, bias, 0.0)

    logit += 1.4 * (prior_campaign_answer_rate - 0.33)
    logit += np.where((campaign_segment == "late_delinquency") & (hours >= 17) & (hours <= 20), 0.30, 0.0)
    logit += rng.normal(0.0, 0.25, size=n_rows)

    probs = 1.0 / (1.0 + np.exp(-logit))
    answered = (rng.random(n_rows) < probs).astype(np.int32)

    return pd.DataFrame(
        {
            "event_timestamp": [ts.isoformat() for ts in timestamps],
            "hour_of_day": hours,
            "day_of_week": days_of_week,
            "attempt_count": attempt_count,
            "hours_since_last_attempt": hours_since_prev,
            "prev_outcome": prev_outcome,
            "campaign_segment": campaign_segment,
            "prior_campaign_answer_rate": prior_campaign_answer_rate,
            "answered": answered,
            "is_synthetic": True,
        }
    )
