"""Non-blocking prediction logging and call-outcome backfill for closed-loop ML drift tracking."""
from datetime import datetime, timezone
import logging
from typing import List, Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from smartdialer.domain.models.campaign import Campaign
from smartdialer.domain.models.ml import MLPredictionRecord
from smartdialer.ml.features import CallAttemptFeatures
from smartdialer.ml.predictor import PredictionResult

logger = logging.getLogger(__name__)


def infer_campaign_features(
    campaign: Campaign,
    now: datetime,
    ewma_answer_rate: float = 0.20,
    avg_attempt_count: int = 1,
) -> CallAttemptFeatures:
    """Build PII-free CallAttemptFeatures from campaign metadata and current UTC time."""
    name_lower = (campaign.name or "").lower()
    if "late" in name_lower:
        segment = "late_delinquency"
    elif "mid" in name_lower:
        segment = "mid_delinquency"
    elif "reminder" in name_lower:
        segment = "reminder"
    else:
        segment = "early_delinquency"

    return CallAttemptFeatures(
        hour_of_day=now.hour,
        day_of_week=now.weekday(),
        attempt_count=avg_attempt_count,
        hours_since_last_attempt=round(max(0.0, campaign.cooldown_period_seconds / 3600.0), 2),
        prev_outcome="NONE" if avg_attempt_count <= 1 else "NO_ANSWER",
        campaign_segment=segment,
        prior_campaign_answer_rate=ewma_answer_rate,
    )


async def log_ml_prediction(
    session: AsyncSession,
    campaign_id: int,
    result: PredictionResult,
    call_ids: Optional[List[int]] = None,
) -> None:
    """
    Persist one MLPredictionRecord per allocated call (or 1 cycle-level record if 0 allocated).
    Wrapped in try/except so telemetry persistence failures never block dialing.
    """
    try:
        targets: List[Optional[int]] = list(call_ids) if call_ids else [None]
        for cid in targets:
            session.add(
                MLPredictionRecord(
                    campaign_id=campaign_id,
                    call_id=cid,
                    model_version=result.model_version,
                    predicted_prob=(
                        result.ml_predicted_prob
                        if result.ml_predicted_prob is not None
                        else result.effective_answer_rate
                    ),
                    ewma_prob=result.ewma_prob,
                    used_source=result.used_source,
                    fallback_reason=result.fallback_reason,
                    features_json=result.features_json,
                )
            )
        await session.commit()
    except Exception as exc:
        logger.warning("Failed to log ML prediction (non-fatal): %s", exc)
        try:
            await session.rollback()
        except Exception:
            pass


async def record_call_outcome(
    session: AsyncSession,
    call_id: int,
    answered: bool,
    now: Optional[datetime] = None,
) -> None:
    """
    Backfill actual_answered on any matching MLPredictionRecord when a call reaches
    a terminal state. Must never raise or disrupt Call FSM commits.
    """
    try:
        ts = now or datetime.now(timezone.utc)
        await session.execute(
            update(MLPredictionRecord)
            .where(
                MLPredictionRecord.call_id == call_id,
                MLPredictionRecord.actual_answered.is_(None),
            )
            .values(
                actual_answered=bool(answered),
                outcome_recorded_at=ts,
            )
        )
    except Exception as exc:
        logger.warning("Failed to backfill ML outcome for call %s (non-fatal): %s", call_id, exc)
