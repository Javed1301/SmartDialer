"""Pydantic response schemas for ML Insights and drift monitoring endpoints."""
from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict


class MLStatusResponse(BaseModel):
    model_ready: bool
    model_version: str
    algorithm: Optional[str]
    is_synthetic_data: bool
    active_source: str  # ML | EWMA_FALLBACK
    load_error: Optional[str]
    drift_detected: bool
    drift_reason: Optional[str]
    total_predictions: int
    ml_predictions_count: int
    ewma_fallback_count: int


class MLMetricsResponse(BaseModel):
    is_synthetic_data: bool
    dataset_note: str
    model_version: str
    algorithm: Optional[str]
    constant_baseline_brier: Optional[float]
    winner_metrics: Dict[str, Any]
    candidates: Dict[str, Any]


class MLDriftResponse(BaseModel):
    is_drifted: bool
    reason: Optional[str]
    resolved_sample_count: int
    rolling_brier_score: Optional[float]
    baseline_brier_score: Optional[float]
    calibration_gap: Optional[float]
    feature_psi: Dict[str, float]
    max_psi: float


class MLPredictionItem(BaseModel):
    id: int
    campaign_id: int
    call_id: Optional[int]
    model_version: str
    predicted_prob: float
    ewma_prob: float
    used_source: str
    fallback_reason: Optional[str]
    actual_answered: Optional[bool]
    outcome_recorded_at: Optional[datetime]
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)
