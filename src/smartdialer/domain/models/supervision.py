"""Domain models for supervisory persistence and audit logs."""
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from smartdialer.domain.models.base import Base, TimestampMixin, utc_now


class SupervisoryAlertRecord(Base, TimestampMixin):
    """
    Persistent audit record of an operational anomaly detected by the supervisory layer.
    Purely advisory and observational; stores evidence without triggering operational mutations.
    """
    __tablename__ = "supervisory_alerts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    alert_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    campaign_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=True, index=True
    )
    source_agent: Mapped[str] = mapped_column(String(64), nullable=False)
    anomaly_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)  # INFO, WARNING, HIGH, CRITICAL
    summary: Mapped[str] = mapped_column(String(256), nullable=False)
    evidence: Mapped[str] = mapped_column(Text, nullable=False)  # JSON-encoded evidence dictionary
    detected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False, index=True
    )
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    correlation_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(
        String(32), default="ACTIVE", nullable=False, index=True
    )  # ACTIVE, RESOLVED, ACKNOWLEDGED

    __table_args__ = (
        Index("idx_supervisory_alerts_campaign_anomaly_status", "campaign_id", "anomaly_type", "status"),
        Index("idx_supervisory_alerts_status_detected", "status", "detected_at"),
    )

    def __repr__(self) -> str:
        return (
            f"<SupervisoryAlertRecord id={self.id} alert_id='{self.alert_id}' "
            f"type='{self.anomaly_type}' severity='{self.severity}' status='{self.status}'>"
        )
