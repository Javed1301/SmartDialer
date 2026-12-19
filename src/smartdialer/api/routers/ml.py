"""Read-only ML Insights and Drift Monitoring API router."""
from typing import List, Optional

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from smartdialer.api.dependencies import get_db_session, get_drift_monitor, get_ml_predictor
from smartdialer.api.schemas.ml import (
    MLDriftResponse,
    MLMetricsResponse,
    MLPredictionItem,
    MLStatusResponse,
)
from smartdialer.core.security import AuthenticatedUser, UserRole, require_roles
from smartdialer.domain.models.ml import MLPredictionRecord
from smartdialer.ml import AnswerProbabilityPredictor, DriftMonitor

router = APIRouter(prefix="/api/ml", tags=["ML Insights"])

_READ_ROLES = require_roles(UserRole.ADMIN, UserRole.SUPERVISOR, UserRole.VIEWER)


@router.get("/status", response_model=MLStatusResponse, status_code=status.HTTP_200_OK)
async def get_ml_status(
    campaign_id: Optional[int] = Query(default=None),
    session: AsyncSession = Depends(get_db_session),
    predictor: AnswerProbabilityPredictor = Depends(get_ml_predictor),
    drift_monitor: DriftMonitor = Depends(get_drift_monitor),
    _user: AuthenticatedUser = Depends(_READ_ROLES),
) -> MLStatusResponse:
    """Return active ML model status, fallback state, and prediction counts."""
    drift = await drift_monitor.evaluate_drift(
        session=session,
        campaign_id=campaign_id,
        metadata=predictor.metadata,
    )
    meta = predictor.metadata or {}

    base_q = select(func.count(MLPredictionRecord.id))
    if campaign_id is not None:
        base_q = base_q.where(MLPredictionRecord.campaign_id == campaign_id)

    total = (await session.execute(base_q)).scalar_one()
    ml_cnt = (
        await session.execute(base_q.where(MLPredictionRecord.used_source == "ML"))
    ).scalar_one()
    ewma_cnt = (
        await session.execute(base_q.where(MLPredictionRecord.used_source == "EWMA_FALLBACK"))
    ).scalar_one()

    active_source = "ML" if (predictor.is_model_ready and not drift.is_drifted) else "EWMA_FALLBACK"
    return MLStatusResponse(
        model_ready=predictor.is_model_ready,
        model_version=predictor.model_version,
        algorithm=meta.get("algorithm"),
        is_synthetic_data=bool(meta.get("is_synthetic_data", True)),
        active_source=active_source,
        load_error=predictor.load_error,
        drift_detected=drift.is_drifted,
        drift_reason=drift.reason,
        total_predictions=total,
        ml_predictions_count=ml_cnt,
        ewma_fallback_count=ewma_cnt,
    )


@router.get("/metrics", response_model=MLMetricsResponse, status_code=status.HTTP_200_OK)
async def get_ml_metrics(
    predictor: AnswerProbabilityPredictor = Depends(get_ml_predictor),
    _user: AuthenticatedUser = Depends(_READ_ROLES),
) -> MLMetricsResponse:
    """Return offline evaluation metrics, model comparison, and calibration curve bins."""
    meta = predictor.metadata or {}
    return MLMetricsResponse(
        is_synthetic_data=bool(meta.get("is_synthetic_data", True)),
        dataset_note=str(
            meta.get(
                "dataset_note",
                "No trained ML artifact loaded; operating in EWMA fallback mode.",
            )
        ),
        model_version=predictor.model_version,
        algorithm=meta.get("algorithm"),
        constant_baseline_brier=meta.get("constant_baseline_brier"),
        winner_metrics=meta.get("winner_metrics", {}),
        candidates=meta.get("candidates", {}),
    )


@router.get("/drift", response_model=MLDriftResponse, status_code=status.HTTP_200_OK)
async def get_ml_drift(
    campaign_id: Optional[int] = Query(default=None),
    session: AsyncSession = Depends(get_db_session),
    predictor: AnswerProbabilityPredictor = Depends(get_ml_predictor),
    drift_monitor: DriftMonitor = Depends(get_drift_monitor),
    _user: AuthenticatedUser = Depends(_READ_ROLES),
) -> MLDriftResponse:
    """Return live rolling Brier score, calibration gap, and feature PSI drift status."""
    drift = await drift_monitor.evaluate_drift(
        session=session,
        campaign_id=campaign_id,
        metadata=predictor.metadata,
    )
    return MLDriftResponse(
        is_drifted=drift.is_drifted,
        reason=drift.reason,
        resolved_sample_count=drift.resolved_sample_count,
        rolling_brier_score=drift.rolling_brier_score,
        baseline_brier_score=drift.baseline_brier_score,
        calibration_gap=drift.calibration_gap,
        feature_psi=drift.feature_psi,
        max_psi=drift.max_psi,
    )


@router.get("/predictions/recent", response_model=List[MLPredictionItem], status_code=status.HTTP_200_OK)
async def get_recent_ml_predictions(
    campaign_id: Optional[int] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    session: AsyncSession = Depends(get_db_session),
    _user: AuthenticatedUser = Depends(_READ_ROLES),
) -> List[MLPredictionRecord]:
    """Return recent PII-free ML prediction & outcome records."""
    query = select(MLPredictionRecord).order_by(MLPredictionRecord.id.desc()).limit(limit)
    if campaign_id is not None:
        query = query.where(MLPredictionRecord.campaign_id == campaign_id)
    return list((await session.execute(query)).scalars().all())
