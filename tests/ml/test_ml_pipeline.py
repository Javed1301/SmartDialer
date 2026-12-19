"""Tests for synthetic dataset determinism, training, calibration, and artifact loading."""
import json

import pytest

from smartdialer.ml import AnswerProbabilityPredictor, CallAttemptFeatures
from smartdialer.ml.dataset import generate_synthetic_call_dataset
from smartdialer.ml.trainer import train_and_evaluate


def test_synthetic_dataset_is_deterministic_and_labeled():
    df1 = generate_synthetic_call_dataset(n_rows=1000, seed=42)
    df2 = generate_synthetic_call_dataset(n_rows=1000, seed=42)
    assert df1.equals(df2)
    assert bool(df1["is_synthetic"].all()) is True
    assert df1.isna().sum().sum() == 0
    assert set(df1["answered"].unique()).issubset({0, 1})


def test_trainer_beats_baseline_and_persists_loadable_artifact(tmp_path):
    artifact = tmp_path / "model.joblib"
    metadata = tmp_path / "meta.json"
    report = tmp_path / "ML_EVALUATION.md"

    meta = train_and_evaluate(
        artifact_path=str(artifact),
        metadata_path=str(metadata),
        report_path=str(report),
        n_rows=4000,
        seed=42,
        model_version="test_v1",
    )

    assert meta["is_synthetic_data"] is True
    win = meta["winner_metrics"]
    assert win["roc_auc"] > 0.68
    assert win["brier_score"] < meta["constant_baseline_brier"]
    assert win["ece"] < 0.05
    assert artifact.exists()
    assert metadata.exists()
    assert report.exists()

    loaded_meta = json.loads(metadata.read_text(encoding="utf-8"))
    assert loaded_meta["is_synthetic_data"] is True

    predictor = AnswerProbabilityPredictor(model_path=str(artifact), metadata_path=str(metadata))
    assert predictor.is_model_ready is True
    assert predictor.model_version == "test_v1"

    pred = predictor.predict(
        features=CallAttemptFeatures(
            hour_of_day=18,
            day_of_week=2,
            attempt_count=1,
            hours_since_last_attempt=0.0,
            prev_outcome="NONE",
            campaign_segment="reminder",
            prior_campaign_answer_rate=0.45,
        ),
        ewma_answer_rate=0.20,
    )
    assert pred.used_source == "ML"
    assert pred.fallback_reason is None
    assert 0.01 <= pred.effective_answer_rate <= 0.99
