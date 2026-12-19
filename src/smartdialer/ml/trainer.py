"""Training, calibration, evaluation, and artifact persistence for answer-probability ML."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Tuple

import joblib
import numpy as np
import pandas as pd
from sklearn.calibration import CalibratedClassifierCV, calibration_curve
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    brier_score_loss,
    log_loss,
    precision_score,
    recall_score,
    roc_auc_score,
)
from sklearn.pipeline import Pipeline

from smartdialer.ml.dataset import generate_synthetic_call_dataset
from smartdialer.ml.features import FEATURE_SCHEMA_HASH, add_derived_features, build_preprocessor


def compute_ece(y_true: np.ndarray, y_prob: np.ndarray, n_bins: int = 10) -> float:
    """Compute Expected Calibration Error (ECE) across uniform probability bins."""
    bins = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    n = len(y_true)
    if n == 0:
        return 0.0
    for i in range(n_bins):
        lo, hi = bins[i], bins[i + 1]
        if i == n_bins - 1:
            mask = (y_prob >= lo) & (y_prob <= hi)
        else:
            mask = (y_prob >= lo) & (y_prob < hi)
        count = int(np.sum(mask))
        if count > 0:
            acc = float(np.mean(y_true[mask]))
            conf = float(np.mean(y_prob[mask]))
            ece += (count / n) * abs(acc - conf)
    return round(float(ece), 5)


def evaluate_predictions(y_true: np.ndarray, y_prob: np.ndarray) -> Dict[str, Any]:
    """Compute classification, calibration, and reliability-curve metrics."""
    y_prob_clipped = np.clip(y_prob, 1e-6, 1.0 - 1e-6)
    y_pred_50 = (y_prob_clipped >= 0.5).astype(int)

    prob_true, prob_pred = calibration_curve(y_true, y_prob_clipped, n_bins=10, strategy="uniform")
    calibration_bins = [
        {
            "mean_predicted": round(float(p_pred), 4),
            "fraction_positive": round(float(p_true), 4),
        }
        for p_true, p_pred in zip(prob_true, prob_pred)
    ]

    return {
        "roc_auc": round(float(roc_auc_score(y_true, y_prob_clipped)), 4),
        "brier_score": round(float(brier_score_loss(y_true, y_prob_clipped)), 5),
        "log_loss": round(float(log_loss(y_true, y_prob_clipped)), 5),
        "ece": compute_ece(y_true, y_prob_clipped, n_bins=10),
        "precision_at_50": round(float(precision_score(y_true, y_pred_50, zero_division=0)), 4),
        "recall_at_50": round(float(recall_score(y_true, y_pred_50, zero_division=0)), 4),
        "positive_rate": round(float(np.mean(y_true)), 4),
        "calibration_bins": calibration_bins,
    }


def _compute_numeric_baseline(df: pd.DataFrame) -> Dict[str, List[float]]:
    """Store decile edges/frequencies for baseline PSI drift checks."""
    stats: Dict[str, List[float]] = {}
    for col in ("attempt_count", "hours_since_last_attempt", "prior_campaign_answer_rate"):
        vals = df[col].to_numpy(dtype=float)
        edges = np.quantile(vals, np.linspace(0.0, 1.0, 6)).tolist()
        stats[col] = [round(float(v), 4) for v in edges]
    return stats


def train_and_evaluate(
    artifact_path: str = "models/answer_prob_v1.joblib",
    metadata_path: str = "models/answer_prob_v1_metadata.json",
    report_path: str = "docs/ML_EVALUATION.md",
    n_rows: int = 25000,
    seed: int = 42,
    model_version: str = "answer_prob_v1",
) -> Dict[str, Any]:
    """
    Train candidate models on chronological split of synthetic call data,
    select lowest-Brier calibrated model, persist artifact & metadata, and write report.
    """
    raw_df = generate_synthetic_call_dataset(n_rows=n_rows, seed=seed)
    df = add_derived_features(raw_df)

    # Strict chronological split: 70% train, 15% validation/calibration, 15% held-out test
    n_train = int(0.70 * len(df))
    n_val = int(0.85 * len(df))
    train_df = df.iloc[:n_train]
    val_df = df.iloc[n_train:n_val]
    test_df = df.iloc[n_val:]

    y_train = train_df["answered"].to_numpy()
    y_val = val_df["answered"].to_numpy()
    y_test = test_df["answered"].to_numpy()

    # Constant baseline predictor (campaign mean answer rate)
    const_prob = np.full_like(y_test, fill_value=float(np.mean(y_train)), dtype=float)
    baseline_brier = round(float(brier_score_loss(y_test, const_prob)), 5)

    # Candidate 1: Logistic Regression (linear baseline)
    lr_pipe = Pipeline(
        [
            ("prep", build_preprocessor()),
            ("clf", LogisticRegression(max_iter=500, C=1.0, random_state=seed)),
        ]
    )
    lr_pipe.fit(train_df, y_train)
    lr_probs = lr_pipe.predict_proba(test_df)[:, 1]
    lr_metrics = evaluate_predictions(y_test, lr_probs)

    # Candidate 2: HistGradientBoosting + Sigmoid Calibration on chronological validation set
    hgb_pipe = Pipeline(
        [
            ("prep", build_preprocessor()),
            (
                "clf",
                HistGradientBoostingClassifier(
                    max_depth=5,
                    learning_rate=0.06,
                    max_iter=150,
                    min_samples_leaf=40,
                    random_state=seed,
                ),
            ),
        ]
    )
    hgb_pipe.fit(train_df, y_train)
    # Calibrate on held-out validation slice (prefit pattern compatible across sklearn >= 1.5)
    try:
        from sklearn.frozen import FrozenEstimator

        cal_hgb = CalibratedClassifierCV(FrozenEstimator(hgb_pipe), method="sigmoid")
        cal_hgb.fit(val_df, y_val)
    except ImportError:
        cal_hgb = CalibratedClassifierCV(hgb_pipe, method="sigmoid", cv="prefit")
        cal_hgb.fit(val_df, y_val)

    hgb_probs = cal_hgb.predict_proba(test_df)[:, 1]
    hgb_metrics = evaluate_predictions(y_test, hgb_probs)

    # Select winning model by lowest Brier score (proper scoring rule for probability calibration)
    if hgb_metrics["brier_score"] <= lr_metrics["brier_score"]:
        winner_name = "CalibratedHistGradientBoosting"
        winner_model = cal_hgb
        winner_metrics = hgb_metrics
    else:
        winner_name = "LogisticRegression"
        winner_model = lr_pipe
        winner_metrics = lr_metrics

    trained_at = datetime.now(timezone.utc).isoformat()
    metadata: Dict[str, Any] = {
        "model_version": model_version,
        "algorithm": winner_name,
        "is_synthetic_data": True,
        "dataset_note": "Trained on deterministic synthetic call-attempt dataset (seed=%d); NOT real borrower data." % seed,
        "feature_schema_hash": FEATURE_SCHEMA_HASH,
        "seed": seed,
        "train_rows": len(train_df),
        "val_rows": len(val_df),
        "test_rows": len(test_df),
        "constant_baseline_brier": baseline_brier,
        "winner_metrics": winner_metrics,
        "candidates": {
            "LogisticRegression": lr_metrics,
            "CalibratedHistGradientBoosting": hgb_metrics,
        },
        "baseline_quantiles": _compute_numeric_baseline(train_df),
        "artifact_path": artifact_path,
        "trained_at": trained_at,
    }

    Path(artifact_path).parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(
        {
            "model": winner_model,
            "feature_schema_hash": FEATURE_SCHEMA_HASH,
            "model_version": model_version,
            "is_synthetic_data": True,
        },
        artifact_path,
    )
    with open(metadata_path, "w", encoding="utf-8") as f:
        json.dump(metadata, f, indent=2)

    if report_path:
        _write_evaluation_report(report_path, metadata)

    return metadata


def _write_evaluation_report(path: str, meta: Dict[str, Any]) -> None:
    lr = meta["candidates"]["LogisticRegression"]
    hgb = meta["candidates"]["CalibratedHistGradientBoosting"]
    win = meta["winner_metrics"]

    lines = [
        "# SmartDialer ML Answer-Probability Evaluation Report",
        "",
        "> **IMPORTANT DISCLOSURE (`is_synthetic_data: true`):** All training, validation, and test metrics below were measured on a **reproducible synthetic call-attempt dataset** (`seed=" + str(meta["seed"]) + "`). They validate pipeline engineering, probability calibration, and drift-fallback behavior — **not** real-world borrower repayment or pickup rates.",
        "",
        "---",
        "",
        "## 1. Dataset & Chronological Split",
        f"- **Total rows:** {meta['train_rows'] + meta['val_rows'] + meta['test_rows']:,} (`is_synthetic=True`)",
        f"- **Train (earliest 70%):** {meta['train_rows']:,}",
        f"- **Validation / Calibration (next 15%):** {meta['val_rows']:,}",
        f"- **Held-out Test (latest 15%):** {meta['test_rows']:,}",
        f"- **Observed Test Positive Rate:** {win['positive_rate']:.2%}",
        f"- **Feature Schema Hash:** `{meta['feature_schema_hash']}`",
        "",
        "## 2. Candidate Model Comparison (Held-Out Test Set)",
        "",
        "| Model | ROC-AUC | Brier Score (lower=better) | Log Loss | ECE (lower=better) | Precision@0.5 | Recall@0.5 |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
        f"| Constant Mean Baseline | 0.5000 | {meta['constant_baseline_brier']} | — | — | — | — |",
        f"| LogisticRegression | {lr['roc_auc']} | {lr['brier_score']} | {lr['log_loss']} | {lr['ece']} | {lr['precision_at_50']} | {lr['recall_at_50']} |",
        f"| **CalibratedHistGradientBoosting** | **{hgb['roc_auc']}** | **{hgb['brier_score']}** | **{hgb['log_loss']}** | **{hgb['ece']}** | **{hgb['precision_at_50']}** | **{hgb['recall_at_50']}** |",
        "",
        f"**Selected Production Artifact:** `{meta['algorithm']}` (`{meta['model_version']}`) saved at `{meta['artifact_path']}`.",
        "",
        "## 3. Calibration Reliability Curve (10 Bins)",
        "",
        "| Mean Predicted Prob | Observed Positive Fraction |",
        "| :---: | :---: |",
    ]
    for b in win["calibration_bins"]:
        lines.append(f"| {b['mean_predicted']:.4f} | {b['fraction_positive']:.4f} |")

    lines.extend([
        "",
        "## 4. Safety & Fallback Guarantees",
        "- Predicted probabilities are clamped to `[0.01, 0.99]`.",
        "- Missing artifact, schema mismatch, exception, or rolling calibration/Brier drift automatically falls back to `EWMAEstimator` (`EWMA_FALLBACK`).",
        "- `PredictivePacingEngine` output remains strictly advisory and is always gated by `SafetyController`.",
        "",
    ])

    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
