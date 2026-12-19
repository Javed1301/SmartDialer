from datetime import datetime
from typing import TYPE_CHECKING, List, Optional

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from smartdialer.domain.enums import ACTIVE_CALL_STATUSES, CallStatus
from smartdialer.domain.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from smartdialer.domain.models.agent import Agent
    from smartdialer.domain.models.borrower import Borrower
    from smartdialer.domain.models.campaign import Campaign
    from smartdialer.domain.models.events import ProviderEventRecord


ACTIVE_CALL_STATUSES_SQL_LIST = ", ".join(f"'{s}'" for s in ACTIVE_CALL_STATUSES)
ACTIVE_AGENT_PREDICATE = f"status IN ({ACTIVE_CALL_STATUSES_SQL_LIST})"


class CallRecord(Base, TimestampMixin):
    """Call domain entity tracking outbound telecom dispatch lifecycle and agent assignment."""
    __tablename__ = "calls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    campaign_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False, index=True
    )
    borrower_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("borrowers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    agent_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("agents.id", ondelete="SET NULL"), nullable=True, index=True
    )
    status: Mapped[str] = mapped_column(
        String(32), default=CallStatus.QUEUED.value, nullable=False, index=True
    )
    provider_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    provider_call_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    bridge_idempotency_key: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    bridge_lease_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    dispatched_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    initiated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    answered_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    failure_reason: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    recovery_claimed_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    recovery_lease_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    recovery_generation: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)

    # Relationships
    campaign: Mapped["Campaign"] = relationship("Campaign", back_populates="calls")
    borrower: Mapped["Borrower"] = relationship("Borrower", back_populates="calls")
    agent: Mapped[Optional["Agent"]] = relationship("Agent", back_populates="calls")
    provider_events: Mapped[List["ProviderEventRecord"]] = relationship("ProviderEventRecord", back_populates="call")

    __table_args__ = (
        # Invariant 2.2: Partial Unique Index ensuring an agent can have at most ONE active call
        # Supported identically across SQLite and PostgreSQL
        Index(
            "idx_calls_active_agent",
            "agent_id",
            unique=True,
            postgresql_where=text(ACTIVE_AGENT_PREDICATE),
            sqlite_where=text(ACTIVE_AGENT_PREDICATE),
        ),
        Index("idx_calls_campaign_status", "campaign_id", "status"),
        Index("idx_calls_recovery_status", "status", "recovery_lease_expires_at"),
    )

    def __repr__(self) -> str:
        return f"<CallRecord id={self.id} status='{self.status}' agent_id={self.agent_id} key='{self.idempotency_key}'>"
