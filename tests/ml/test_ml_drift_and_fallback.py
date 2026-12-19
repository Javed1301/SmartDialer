"""Tests for ML missing/corrupt artifact fallback, rolling drift detection, and outcome backfill."""
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from smartdialer.domain.enums import CampaignStatus, DialingMode
from smartdialer.domain.models import Campaign, MLPredictionRecord
from smartdialer.ml import AnswerProbabilityPredictor, CallAttemptFeatures, DriftMonitor
from smartdialer.ml.feedback import record_call_outcome


def _sample_features() -> CallAttemptFeatures:
    return CallAttemptFeatures(
        hour_of_day=11,
        day_of_week=1,
        attempt_count=2,
        hours_since_last_attempt=12.0,
        prev_outcome="NO_ANSWER",
        campaign_segment="early_delinquency",
        prior_campaign_answer_rate=0.30,
    )


def test_missing_and_corrupt_artifacts_fall_back_to_ewma(tmp_path):
    missing = AnswerProbabilityPredictor(model_path=str(tmp_path / "does_not_exist.joblib"))
    res1 = missing.predict(_sample_features(), ewma_answer_rate=0.27)
    assert res1.used_source == "EWMA_FALLBACK"
    assert res1.fallback_reason == "MODEL_UNAVAILABLE"
    assert res1.effective_answer_rate == 0.27

    corrupt_path = tmp_path / "corrupt.joblib"
    corrupt_path.write_text("not-a-valid-pickle", encoding="utf-8")
    corrupt = AnswerProbabilityPredictor(model_path=str(corrupt_path))
    res2 = corrupt.predict(_sample_features(), ewma_answer_rate=0.31)
    assert res2.used_source == "EWMA_FALLBACK"
    assert res2.fallback_reason == "MODEL_LOAD_ERROR"
    assert res2.effective_answer_rate == 0.31


@pytest.mark.asyncio
async def test_drift_monitor_trips_ewma_fallback_on_severe_miscalibration(session_factory):
    async with session_factory() as session:
        camp = Campaign(
            name="Drift Test Camp",
            status=CampaignStatus.ACTIVE.value,
            dialing_mode=DialingMode.PREDICTIVE.value,
            max_concurrent_calls=5,
            target_abandonment_rate=0.03,
            provider_name="mock_a",
            version=1,
        )
        session.add(camp)
        await session.flush()

        # Insert 60 ML predictions predicting 0.85 where actual_answered is False -> Brier ~0.72!
        feats_json = _sample_features().to_safe_json()
        for _ in range(60):
            session.add(
                MLPredictionRecord(
                    campaign_id=camp.id,
                    call_id=None,
                    model_version="answer_prob_v1",
                    predicted_prob=0.85,
                    ewma_prob=0.20,
                    used_source="ML",
                    fallback_reason=None,
                    features_json=feats_json,
                    actual_answered=False,
                    outcome_recorded_at=datetime.now(timezone.utc),
                )
            )
        await session.commit()
        camp_id = camp.id

    monitor = DriftMonitor(min_samples=50, max_brier_degradation=0.08, max_calibration_gap=0.15)
    async with session_factory() as session:
        report = await monitor.evaluate_drift(
            session=session,
            campaign_id=camp_id,
            metadata={"winner_metrics": {"brier_score": 0.20}},
        )
        assert report.is_drifted is True
        assert report.reason is not None and "DRIFT_" in report.reason
        assert report.resolved_sample_count == 60

    predictor = AnswerProbabilityPredictor(model_path="models/answer_prob_v1.joblib")
    fallback_res = predictor.predict(
        _sample_features(),
        ewma_answer_rate=0.22,
        drift_detected=report.is_drifted,
        drift_reason=report.reason,
    )
    assert fallback_res.used_source == "EWMA_FALLBACK"
    assert fallback_res.effective_answer_rate == 0.22
