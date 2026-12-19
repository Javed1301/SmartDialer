"""Runtime ML answer-probability predictor with strict bounds and EWMA fallback."""
import json
import logging
import math
import os
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional

import joblib

from smartdialer.metrics.registry import (
    ML_INFERENCE_LATENCY_SECONDS,
    ML_PREDICTIONS_TOTAL,
)
from smartdialer.ml.features import (
    FEATURE_SCHEMA_HASH,
    CallAttemptFeatures,
    features_list_to_dataframe,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PredictionResult:
    """Structured prediction output indicating whether ML or EWMA fallback was used."""

    effective_answer_rate: float
    ml_predicted_prob: Optional[float]
    ewma_prob: float
    used_source: str  # "ML" | "EWMA_FALLBACK"
    model_version: str
    fallback_reason: Optional[str]
    features_json: str
    is_synthetic_data: bool = True
    latency_ms: float = 0.0


class AnswerProbabilityPredictor:
    """
    Loads a versioned scikit-learn artifact lazily and predicts bounded [0.01, 0.99]
    answer probabilities, falling back safely to EWMAEstimator on any anomaly or drift.
    """

    def __init__(
        self,
        model_path: str = "models/answer_prob_v1.joblib",
        metadata_path: str = "models/answer_prob_v1_metadata.json",
        min_prob: float = 0.01,
        max_prob: float = 0.99,
    ):
        self.model_path = model_path
        self.metadata_path = metadata_path
        self.min_prob = min_prob
        self.max_prob = max_prob
        self._bundle: Optional[Dict[str, Any]] = None
        self._metadata: Optional[Dict[str, Any]] = None
        self._load_error: Optional[str] = None
        self._loaded: bool = False

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if not os.path.exists(self.model_path):
            self._load_error = "MODEL_UNAVAILABLE"
            logger.warning("ML artifact not found at '%s'; using EWMA fallback.", self.model_path)
            return
        try:
            bundle = joblib.load(self.model_path)
            if not isinstance(bundle, dict) or "model" not in bundle:
                self._load_error = "INVALID_MODEL_BUNDLE"
                return
            if bundle.get("feature_schema_hash") != FEATURE_SCHEMA_HASH:
                self._load_error = "SCHEMA_HASH_MISMATCH"
                logger.warning(
                    "ML artifact schema mismatch (%s != %s); using EWMA fallback.",
                    bundle.get("feature_schema_hash"),
                    FEATURE_SCHEMA_HASH,
                )
                return
            self._bundle = bundle
            if os.path.exists(self.metadata_path):
                with open(self.metadata_path, "r", encoding="utf-8") as f:
                    self._metadata = json.load(f)
            self._load_error = None
        except Exception as exc:
            self._load_error = "MODEL_LOAD_ERROR"
            logger.error("Failed loading ML artifact '%s': %s", self.model_path, exc)

    def reload(self) -> None:
        """Reset cached bundle so artifact reload can be tested cleanly."""
        self._bundle = None
        self._metadata = None
        self._load_error = None
        self._loaded = False
        self._ensure_loaded()

    @property
    def is_model_ready(self) -> bool:
        self._ensure_loaded()
        return self._bundle is not None and self._load_error is None

    @property
    def model_version(self) -> str:
        self._ensure_loaded()
        if self._bundle:
            return str(self._bundle.get("model_version", "unknown"))
        return "none"

    @property
    def metadata(self) -> Optional[Dict[str, Any]]:
        self._ensure_loaded()
        return self._metadata

    @property
    def load_error(self) -> Optional[str]:
        self._ensure_loaded()
        return self._load_error

    def predict(
        self,
        features: CallAttemptFeatures,
        ewma_answer_rate: float,
        drift_detected: bool = False,
        drift_reason: Optional[str] = None,
    ) -> PredictionResult:
        """
        Predict bounded answer probability for a feature snapshot.
        Automatically falls back to `ewma_answer_rate` if model is unavailable,
        drifted, or produces non-finite/invalid output.
        """
        safe_ewma = max(self.min_prob, min(self.max_prob, float(ewma_answer_rate)))
        features_json = features.to_safe_json()
        self._ensure_loaded()

        if drift_detected:
            reason = drift_reason or "DRIFT_DETECTED"
            ML_PREDICTIONS_TOTAL.labels(source="ewma_fallback").inc()
            return PredictionResult(
                effective_answer_rate=safe_ewma,
                ml_predicted_prob=None,
                ewma_prob=safe_ewma,
                used_source="EWMA_FALLBACK",
                model_version=self.model_version,
                fallback_reason=reason,
                features_json=features_json,
            )

        if not self.is_model_ready or self._bundle is None:
            reason = self._load_error or "MODEL_UNAVAILABLE"
            ML_PREDICTIONS_TOTAL.labels(source="ewma_fallback").inc()
            return PredictionResult(
                effective_answer_rate=safe_ewma,
                ml_predicted_prob=None,
                ewma_prob=safe_ewma,
                used_source="EWMA_FALLBACK",
                model_version="none",
                fallback_reason=reason,
                features_json=features_json,
            )

        t0 = time.perf_counter()
        try:
            df = features_list_to_dataframe([features])
            raw_prob = float(self._bundle["model"].predict_proba(df)[:, 1][0])
            latency_sec = time.perf_counter() - t0
            ML_INFERENCE_LATENCY_SECONDS.observe(latency_sec)

            if not math.isfinite(raw_prob):
                ML_PREDICTIONS_TOTAL.labels(source="ewma_fallback").inc()
                return PredictionResult(
                    effective_answer_rate=safe_ewma,
                    ml_predicted_prob=None,
                    ewma_prob=safe_ewma,
                    used_source="EWMA_FALLBACK",
                    model_version=self.model_version,
                    fallback_reason="NON_FINITE_PREDICTION",
                    features_json=features_json,
                    latency_ms=round(latency_sec * 1000.0, 3),
                )

            clamped = round(max(self.min_prob, min(self.max_prob, raw_prob)), 4)
            ML_PREDICTIONS_TOTAL.labels(source="ml").inc()
            return PredictionResult(
                effective_answer_rate=clamped,
                ml_predicted_prob=clamped,
                ewma_prob=safe_ewma,
                used_source="ML",
                model_version=self.model_version,
                fallback_reason=None,
                features_json=features_json,
                latency_ms=round(latency_sec * 1000.0, 3),
            )
        except Exception as exc:
            logger.error("ML inference error (falling back to EWMA): %s", exc)
            ML_PREDICTIONS_TOTAL.labels(source="ewma_fallback").inc()
            return PredictionResult(
                effective_answer_rate=safe_ewma,
                ml_predicted_prob=None,
                ewma_prob=safe_ewma,
                used_source="EWMA_FALLBACK",
                model_version=self.model_version,
                fallback_reason="PREDICTION_ERROR",
                features_json=features_json,
            )
