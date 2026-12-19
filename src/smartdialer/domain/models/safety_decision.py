from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from smartdialer.domain.models.base import Base, utc_now


class SafetyDecisionRecord(Base):
    """Audit log of all decisions evaluated by the Independent Safety Controller."""
    __tablename__ = "safety_decisions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    campaign_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False, index=True
    )
    requested_calls: Mapped[int] = mapped_column(Integer, nullable=False)
    approved_calls: Mapped[int] = mapped_column(Integer, nullable=False)
    decision: Mapped[str] = mapped_column(String(32), nullable=False)  # APPROVE, REDUCE, REJECT, PROGRESSIVE_FALLBACK
    reason: Mapped[str] = mapped_column(String(256), nullable=False)
    available_agents: Mapped[int] = mapped_column(Integer, nullable=False)
    ringing_calls: Mapped[int] = mapped_column(Integer, nullable=False)
    metrics_snapshot: Mapped[str] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False, index=True
    )

    __table_args__ = (
        Index("idx_safety_decisions_campaign_created", "campaign_id", "created_at"),
    )

    def __repr__(self) -> str:
        return f"<SafetyDecisionRecord id={self.id} campaign={self.campaign_id} decision='{self.decision}' approved={self.approved_calls}>"
