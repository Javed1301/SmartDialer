# SmartDialer ML Answer-Probability Evaluation Report

> **IMPORTANT DISCLOSURE (`is_synthetic_data: true`):** All training, validation, and test metrics below were measured on a **reproducible synthetic call-attempt dataset** (`seed=42`). They validate pipeline engineering, probability calibration, and drift-fallback behavior — **not** real-world borrower repayment or pickup rates.

---

## 1. Dataset & Chronological Split
- **Total rows:** 25,000 (`is_synthetic=True`)
- **Train (earliest 70%):** 17,500
- **Validation / Calibration (next 15%):** 3,750
- **Held-out Test (latest 15%):** 3,750
- **Observed Test Positive Rate:** 35.87%
- **Feature Schema Hash:** `60e1e97ee7f29de9`

## 2. Candidate Model Comparison (Held-Out Test Set)

| Model | ROC-AUC | Brier Score (lower=better) | Log Loss | ECE (lower=better) | Precision@0.5 | Recall@0.5 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| Constant Mean Baseline | 0.5000 | 0.23009 | — | — | — | — |
| LogisticRegression | 0.7042 | 0.20333 | 0.59187 | 0.0169 | 0.6055 | 0.3138 |
| **CalibratedHistGradientBoosting** | **0.6977** | **0.20475** | **0.59506** | **0.01679** | **0.6006** | **0.3108** |

**Selected Production Artifact:** `LogisticRegression` (`answer_prob_v1`) saved at `models/answer_prob_v1.joblib`.

## 3. Calibration Reliability Curve (10 Bins)

| Mean Predicted Prob | Observed Positive Fraction |
| :---: | :---: |
| 0.0817 | 0.0152 |
| 0.1565 | 0.1453 |
| 0.2498 | 0.2405 |
| 0.3485 | 0.3529 |
| 0.4484 | 0.4707 |
| 0.5425 | 0.5787 |
| 0.6469 | 0.6019 |
| 0.7396 | 0.7436 |
| 0.8127 | 0.6667 |

## 4. Safety & Fallback Guarantees
- Predicted probabilities are clamped to `[0.01, 0.99]`.
- Missing artifact, schema mismatch, exception, or rolling calibration/Brier drift automatically falls back to `EWMAEstimator` (`EWMA_FALLBACK`).
- `PredictivePacingEngine` output remains strictly advisory and is always gated by `SafetyController`.
