from datetime import datetime
from typing import TYPE_CHECKING, List, Optional

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from smartdialer.domain.enums import BorrowerStatus
from smartdialer.domain.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from smartdialer.domain.models.call import CallRecord
    from smartdialer.domain.models.campaign import Campaign


class Borrower(Base, TimestampMixin):
    """Borrower domain entity representing loan debtor contact candidate."""
    __tablename__ = "borrowers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    campaign_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    phone_number: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    status: Mapped[str] = mapped_column(
        String(32), default=BorrowerStatus.PENDING.value, nullable=False, index=True
    )
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_attempt_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    cooldown_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    reserved_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)

    # Relationships
    campaign: Mapped["Campaign"] = relationship("Campaign", back_populates="borrowers")
    calls: Mapped[List["CallRecord"]] = relationship("CallRecord", back_populates="borrower")

    __table_args__ = (
        Index("idx_borrowers_selection", "campaign_id", "status", "attempt_count", "cooldown_until"),
    )

    def __repr__(self) -> str:
        return f"<Borrower id={self.id} phone='{self.phone_number}' status='{self.status}' attempts={self.attempt_count}>"
