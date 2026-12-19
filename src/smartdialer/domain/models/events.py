from datetime import datetime
from typing import TYPE_CHECKING, Optional

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from smartdialer.domain.enums import OutboxStatus, ProviderEventStatus
from smartdialer.domain.models.base import Base, TimestampMixin, utc_now

if TYPE_CHECKING:
    from smartdialer.domain.models.call import CallRecord


class OutboxEvent(Base, TimestampMixin):
    """Transactional outbox table ensuring at-least-once asynchronous message dispatch."""
    __tablename__ = "outbox_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    aggregate_type: Mapped[str] = mapped_column(String(64), nullable=False)
    aggregate_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    payload: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), default=OutboxStatus.PENDING.value, nullable=False, index=True
    )
    retry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    lease_generation: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    processed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    locked_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    locked_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)

    __table_args__ = (
        Index("idx_outbox_status_created", "status", "created_at"),
        Index("idx_outbox_status_locked", "status", "locked_until"),
    )

    def __repr__(self) -> str:
        return f"<OutboxEvent id={self.id} agg={self.aggregate_type}:{self.aggregate_id} event={self.event_type} status={self.status}>"


class ProviderEventRecord(Base):
    """Immutable audit log of all inbound telecom carrier webhook events with strict deduplication."""
    __tablename__ = "provider_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    provider_name: Mapped[str] = mapped_column(String(64), nullable=False, default="unknown", index=True)
    provider_event_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    provider_call_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    call_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("calls.id", ondelete="SET NULL"), nullable=True, index=True
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    sequence_number: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    provider_timestamp: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    payload: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        String(32), default=ProviderEventStatus.PENDING.value, nullable=False, index=True
    )
    processing_outcome: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    processed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    locked_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    locked_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    claim_generation: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    # Relationships
    call: Mapped[Optional["CallRecord"]] = relationship("CallRecord", back_populates="provider_events")

    __table_args__ = (
        Index("idx_provider_events_identity", "provider_name", "provider_event_id", unique=True),
        Index("idx_provider_events_status_received", "status", "received_at"),
        Index("idx_provider_events_status_locked", "status", "locked_until"),
    )

    def __repr__(self) -> str:
        return f"<ProviderEventRecord id={self.id} provider='{self.provider_name}' event_id='{self.provider_event_id}' type='{self.event_type}' status='{self.status}'>"
