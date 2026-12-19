"""Domain models for ML answer-probability predictions and offline model runs."""
from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from smartdialer.domain.models.base import Base, TimestampMixin, utc_now


class MLPredictionRecord(Base, TimestampMixin):
    """
    Logs each runtime answer-probability prediction (or EWMA fallback) and its
    eventually resolved call outcome for live calibration and drift monitoring.
    Never stores borrower PII.
    """

    __tablename__ = "ml_predictions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    campaign_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False, index=True
    )
    call_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("calls.id", ondelete="SET NULL"), nullable=True, index=True
    )
    model_version: Mapped[str] = mapped_column(String(64), nullable=False)
    predicted_prob: Mapped[float] = mapped_column(Float, nullable=False)
    ewma_prob: Mapped[float] = mapped_column(Float, nullable=False)
    used_source: Mapped[str] = mapped_column(String(32), nullable=False, index=True)  # ML | EWMA_FALLBACK
    fallback_reason: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    features_json: Mapped[str] = mapped_column(Text, nullable=False)
    actual_answered: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True, index=True)
    outcome_recorded_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("idx_ml_predictions_campaign_created", "campaign_id", "created_at"),
        Index("idx_ml_predictions_source_outcome", "used_source", "actual_answered"),
    )


class MLModelRunRecord(Base):
    """Stores metadata and offline evaluation metrics for trained ML model artifacts."""

    __tablename__ = "ml_model_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    model_version: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    algorithm: Mapped[str] = mapped_column(String(64), nullable=False)
    is_synthetic_data: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    train_rows: Mapped[int] = mapped_column(Integer, nullable=False)
    val_rows: Mapped[int] = mapped_column(Integer, nullable=False)
    roc_auc: Mapped[float] = mapped_column(Float, nullable=False)
    brier_score: Mapped[float] = mapped_column(Float, nullable=False)
    ece: Mapped[float] = mapped_column(Float, nullable=False)
    precision_at_50: Mapped[float] = mapped_column(Float, nullable=False)
    recall_at_50: Mapped[float] = mapped_column(Float, nullable=False)
    artifact_path: Mapped[str] = mapped_column(String(256), nullable=False)
    trained_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
