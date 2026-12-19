# DAY 3 — Real Machine Learning Pipeline (Answer-Probability Prediction)

> **Parent Plan:** [MASTER_ROADMAP.md](file:///d:/Javed/CredResolve/docs/roadmap/MASTER_ROADMAP.md)  
> **Estimated Time:** 10.5 hours  
> **Git Tag Target:** `v0.3.0-ml`

---

## 1. Objective

Implement **Paradigm #2 (Predictive Models / ML)** from Deriv's JD using `scikit-learn`: reproducible synthetic historical call data (explicitly labeled synthetic), feature engineering, calibrated answer-probability training & evaluation (`ROC-AUC`, `Brier score`, `ECE`/calibration, precision/recall), versioned model persistence, runtime prediction service integrated cleanly into `PredictivePacingEngine`, **confidence- and drift-gated fallback to existing `EWMAEstimator`**, and prediction-vs-outcome logging for closed-loop monitoring.

**Safety invariant:** ML output is strictly an advisory `answer_rate_estimate` fed to `PredictivePacingEngine` → `SafetyController`. A broken, missing, uncalibrated, or adversarial ML prediction can **never** bypass `SafetyController` or produce `> 1.0` / `<= 0.0` probabilities.

---

## 2. Starting State

- Day 2 completed (`v0.2.0-infra`): Docker Compose running with PostgreSQL 16 + Redis 7 + API + Worker.
- `scikit-learn 1.7.2`, `numpy 2.3.2`, `pandas 2.3.3` already installed locally (ensure pinned in `requirements.txt` & Docker image).
- Existing pacing engine: `src/smartdialer/application/pacing/{engine,ewma,models}.py` (`PacingTelemetry.ewma_answer_rate` already accepts `(0.0, 1.0]`).

---

## 3. Detailed Implementation Tasks

| # | Task | Est. | Depends On |
| :-: | :--- | :-: | :-: |
| 3.1 | **Database migration `0005_add_ml_tables.py`.** Add ORM model `src/smartdialer/domain/models/ml.py`: `ml_predictions` (`id`, `campaign_id`, `call_id` nullable FK, `model_version`, `predicted_prob`, `ewma_prob`, `used_source` enum `ML|EWMA_FALLBACK`, `fallback_reason`, `features_json`, `actual_answered` nullable bool, `outcome_recorded_at`, `created_at`) and `ml_model_runs` (`model_version`, `algorithm`, `is_synthetic_data=True`, `train_rows`, `val_rows`, `roc_auc`, `brier_score`, `ece`, `precision_at_50`, `recall_at_50`, `artifact_path`, `trained_at`). Keep borrower PII **completely out** of `features_json`. | 1.0h | Day 2 |
| 3.2 | **Reproducible synthetic dataset generator (`src/smartdialer/ml/dataset.py`).** Generate 25,000+ realistic call attempt rows (fixed seed, saved to CSV or generated deterministically) across 4 campaign segments (`early_delinquency`, `mid_delinquency`, `late_delinquency`, `reminder`) with non-linear realistic patterns: hour-of-day peaks (10–12, 17–20), day-of-week effects (weekday vs weekend), decaying answer prob by `attempt_count`, recovery with `hours_since_last_attempt`, `prev_outcome` (`NO_ANSWER`, `BUSY`, `VOICEMAIL`, `ANSWERED_PTP`, `CALLBACK_REQUESTED`), and realistic label noise. **Stamp every artifact and doc with `is_synthetic: true`.** | 1.25h | — |
| 3.3 | **Feature engineering pipeline (`src/smartdialer/ml/features.py`).** Define Pydantic/dataclass `CallAttemptFeatures` with strict validation & clipping (cyclic `sin`/`cos` hour & day encoding, attempt bucket, log `hours_since_last_attempt`, one-hot `prev_outcome` and `campaign_segment`, `prior_campaign_answer_rate`). Build a shared `sklearn.compose.ColumnTransformer` used identically in training and inference (zero train/serve skew). | 1.0h | 3.2 |
| 3.4 | **Training, calibration & evaluation (`src/smartdialer/ml/trainer.py` + `scripts/train_ml_model.py`).** Time-split train/validation/test (no random leakage!). Train and compare 2 models: **Calibrated `LogisticRegression` (baseline)** vs **`HistGradientBoostingClassifier` + `CalibratedClassifierCV` (isotonic/sigmoid)**. Evaluate both on held-out test set: **ROC-AUC**, **Brier score**, **Expected Calibration Error (ECE)**, **Log Loss**, **Precision & Recall** at threshold `0.5` and optimal F1, plus reliability-diagram bin data (JSON for Day 5 React chart!). Save winning artifact via `joblib` to `models/answer_prob_v1.joblib` + `models/answer_prob_v1_metadata.json` (`is_synthetic: true`, feature schema hash, calibration curve bins, baseline feature stats for drift checks). Generate `docs/ML_EVALUATION.md`. | 2.0h | 3.3 |
| 3.5 | **Runtime `AnswerProbabilityPredictor` & drift monitor (`src/smartdialer/ml/{predictor,drift_monitor}.py`).** Load artifact once lazily at startup with explicit failure trapping (missing file, corrupt pickle, schema hash mismatch → graceful `EWMA_FALLBACK`). Implement probability clamping `[0.01, 0.99]`. Implement **DriftMonitor** computing: (a) rolling Brier/calibration error over resolved predictions in `ml_predictions` vs training baseline, (b) simple **PSI (Population Stability Index)** on numeric features, and (c) minimum resolved sample gate (`n >= 50` before trusting drift alert). Auto-trigger `EWMA_FALLBACK` with clear `fallback_reason` (`MODEL_UNAVAILABLE`, `LOW_CONFIDENCE`, `DRIFT_DETECTED`, `PREDICTION_ERROR`, `STALE_FEATURES`) when thresholds trip. | 2.0h | 3.1, 3.4 |
| 3.6 | **Integrate with `PredictivePacingEngine` & feedback logger.** Add **minimal, backwards-compatible** optional integration in `src/smartdialer/application/pacing/models.py` (`prediction_source: str = "EWMA"`, `ml_predicted_rate: Optional[float] = None`, `fallback_reason: Optional[str] = None`) and `src/smartdialer/api/routers/dialer.py` + `campaign_scheduler.py`: query `AnswerProbabilityPredictor` for batch/campaign segment estimate, pass effective clamped `answer_rate` into `PacingTelemetry.ewma_answer_rate`, log prediction row to `ml_predictions`, and wire outcome backfill in `ProviderEventProcessor` / `worker.py` (when a call reaches terminal `COMPLETED`/`FAILED` with evidence of answered/unanswered, update `actual_answered` + `outcome_recorded_at`!). **Do NOT alter `SafetyController` or the turnover formula math!** | 1.5h | 3.5 |
| 3.7 | **ML Insights API router (`src/smartdialer/api/routers/ml.py`).** Expose authenticated read-only endpoints for Day 5 frontend & Day 4 agent tool: `GET /api/ml/status` (loaded model version, `is_synthetic`, active source `ML|EWMA_FALLBACK`, drift state, fallback count), `GET /api/ml/metrics` (offline eval metrics, calibration curve bins, model comparison table), `GET /api/ml/predictions/recent` (bounded, no PII), and `GET /api/ml/drift` (rolling Brier vs baseline, PSI per feature, predicted vs actual trend). | 0.75h | 3.5, 3.6 |
| 3.8 | **Comprehensive ML & safety tests.** Create `tests/ml/test_ml_pipeline.py` (dataset determinism, no NaN/leakage, train beats random/constant baseline, saved artifact loads cleanly), `tests/ml/test_ml_drift_and_fallback.py` (missing artifact → EWMA, corrupt artifact → EWMA, injected label shift triggers drift → EWMA fallback, out-of-bounds clamped), and `tests/ml/test_ml_safety_non_bypass.py` (even if a mock ML predictor returns `0.001` or `100.0` or raises `RuntimeError`, `SafetyController` still clamps/rejects safely!). | 1.0h | 3.6, 3.7 |

---

## 4. Files and Directories

**Created:**
- `alembic/versions/0005_add_ml_tables.py`
- `src/smartdialer/domain/models/ml.py`
- `src/smartdialer/ml/{__init__,dataset,features,trainer,predictor,drift_monitor,feedback}.py`
- `scripts/train_ml_model.py`
- `models/answer_prob_v1.joblib`, `models/answer_prob_v1_metadata.json`
- `src/smartdialer/api/routers/ml.py`, `src/smartdialer/api/schemas/ml.py`
- `docs/ML_EVALUATION.md`
- `tests/ml/{test_ml_pipeline,test_ml_drift_and_fallback,test_ml_safety_non_bypass}.py`

**Modified:**
- `src/smartdialer/domain/models/__init__.py`
- `src/smartdialer/application/pacing/models.py` (backwards-compatible optional metadata fields only)
- `src/smartdialer/api/routers/dialer.py`, `src/smartdialer/api/app.py`, `src/smartdialer/api/dependencies.py`
- `src/smartdialer/infrastructure/workers/campaign_scheduler.py`
- `src/smartdialer/application/events/provider_event_processor.py` (non-blocking outcome backfill hook)
- `src/smartdialer/metrics/registry.py` (`ml_predictions_total{source=ml|ewma}`, `ml_drift_active`, `ml_inference_latency_ms`)

---

## 5. Technology & Dependencies

- `scikit-learn>=1.5.0` (installed: `1.7.2`)
- `numpy>=2.0.0` (installed: `2.3.2`)
- `pandas>=2.2.0` (installed: `2.3.3`)
- `joblib>=1.4.0` (installed with scikit-learn; declare explicitly in `requirements.txt`)

---

## 6. Dependencies

- Requires Day 1 (`core/config.py`, `worker.py`, `campaign_scheduler.py`, auth) and Day 2 (migration workflow on Postgres 16).
- Day 4's LangGraph agent will reuse `GET /api/ml/drift` logic as a read-only tool (`get_ml_drift_report`).
- Day 5's React **ML Insights** view directly consumes `/api/ml/*`.

---

## 7. Testing Strategy

- `python scripts/train_ml_model.py` runs end-to-end in < 15s and emits model artifact + metadata JSON + `docs/ML_EVALUATION.md`.
- Assert realistic offline bounds on held-out test set: `ROC-AUC > 0.70`, `Brier score < baseline constant predictor`, `ECE < 0.05`.
- Run `pytest tests/ml/ tests/unit/test_predictive_pacing_engine.py tests/unit/test_safety_non_bypassability.py -v`.
- Run migration `0005` on both SQLite and live PostgreSQL 16.
- Verify manually: rename `models/answer_prob_v1.joblib`, restart API → `/api/ml/status` shows `EWMA_FALLBACK` (`MODEL_UNAVAILABLE`), `/api/dialer/run` still works cleanly!

---

## 8. Acceptance Criteria

- [ ] Real `scikit-learn` pipeline trains, evaluates, calibrates, saves, and loads reproducibly (seed-fixed).
- [ ] All synthetic data & metrics are explicitly labeled `is_synthetic: true` in code, API, metadata, and `docs/ML_EVALUATION.md`.
- [ ] `PredictivePacingEngine` uses ML answer probability when healthy and automatically falls back to `EWMAEstimator` on missing artifact, error, low confidence, or drift.
- [ ] Predictions and resolved `actual_answered` outcomes persist in `ml_predictions`.
- [ ] `SafetyController` tests prove extreme/broken ML outputs cannot bypass safety clamps.
- [ ] `/api/ml/*` endpoints return real metrics, calibration bins, and drift status.

---

## 9. Expected Deliverables

- `src/smartdialer/ml/` module + `scripts/train_ml_model.py`.
- Trained artifact + `models/answer_prob_v1_metadata.json` + `docs/ML_EVALUATION.md`.
- Migration `0005_add_ml_tables.py` + `ml_predictions` feedback loop.
- `/api/ml/*` endpoints + passing `tests/ml/` suite.

---

## 10. Risks & Contingency

- **Risk:** `joblib` artifact pickled on Python 3.13/sklearn 1.7.2 fails to load in Python 3.12 container → *Mitigation:* Always run `scripts/train_ml_model.py` **inside the Docker image** (or pin exact `scikit-learn` version in `requirements.txt` and train during build/init step if artifact missing).
- **Risk:** Outcome backfill slows down `ProviderEventProcessor` → *Mitigation:* Guard backfill in `try/except` with logging so ML logging failure can **never** roll back a critical Call FSM transition!
- **Contingency:** If `HistGradientBoostingClassifier` calibration takes >30 min tuning, ship calibrated `LogisticRegression` vs uncalibrated HGB comparison and pick the best-calibrated model honestly.

---

## 11. Git Checkpoints

1. `feat(ml): add migration 0005 and ORM models for predictions and training runs`
2. `feat(ml): add synthetic dataset generator, feature pipeline, and trainer`
3. `feat(ml): add AnswerProbabilityPredictor, drift monitor, and EWMA fallback`
4. `feat(pacing): integrate ML predictor and safe outcome backfill; add /api/ml router`
5. `test(ml): add pipeline, drift fallback, and safety non-bypassability tests` → tag **`v0.3.0-ml`**
