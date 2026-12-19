from datetime import datetime
from typing import TYPE_CHECKING, List, Optional
from sqlalchemy import String, Integer, Float, DateTime
from sqlalchemy.orm import Mapped, mapped_column, relationship

from smartdialer.domain.enums import CampaignStatus, DialingMode
from smartdialer.domain.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from smartdialer.domain.models.agent import Agent
    from smartdialer.domain.models.borrower import Borrower
    from smartdialer.domain.models.call import CallRecord


class Campaign(Base, TimestampMixin):
    """Campaign domain entity representing outbound dialing parameters."""
    __tablename__ = "campaigns"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), default=CampaignStatus.ACTIVE.value, nullable=False)
    dialing_mode: Mapped[str] = mapped_column(String(32), default=DialingMode.PROGRESSIVE.value, nullable=False)
    max_concurrent_calls: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    target_abandonment_rate: Mapped[float] = mapped_column(Float, default=0.03, nullable=False)
    max_attempts_per_borrower: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    cooldown_period_seconds: Mapped[int] = mapped_column(Integer, default=3600, nullable=False)
    provider_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, default="mock_a")
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)

    # Relationships
    agents: Mapped[List["Agent"]] = relationship("Agent", back_populates="campaign", cascade="all")
    borrowers: Mapped[List["Borrower"]] = relationship("Borrower", back_populates="campaign", cascade="all")
    calls: Mapped[List["CallRecord"]] = relationship("CallRecord", back_populates="campaign")

    def __repr__(self) -> str:
        return f"<Campaign id={self.id} name='{self.name}' status='{self.status}' mode='{self.dialing_mode}'>"
