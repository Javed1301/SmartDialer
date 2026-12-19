from datetime import datetime
from typing import TYPE_CHECKING, List, Optional

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from smartdialer.domain.enums import AgentStatus
from smartdialer.domain.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from smartdialer.domain.models.call import CallRecord
    from smartdialer.domain.models.campaign import Campaign


class Agent(Base, TimestampMixin):
    """Agent domain entity representing call center operator state and occupancy."""
    __tablename__ = "agents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    campaign_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("campaigns.id", ondelete="SET NULL"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), default=AgentStatus.OFFLINE.value, nullable=False, index=True
    )
    current_call_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    last_heartbeat_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    reserved_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    bridge_lease_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)

    # Relationships
    campaign: Mapped[Optional["Campaign"]] = relationship("Campaign", back_populates="agents")
    calls: Mapped[List["CallRecord"]] = relationship("CallRecord", back_populates="agent")

    __table_args__ = (
        Index("idx_agents_status_heartbeat", "status", "last_heartbeat_at"),
    )

    def is_heartbeat_stale(self, threshold_seconds: float = 45.0, now: Optional[datetime] = None) -> bool:
        """Return True if last heartbeat is older than threshold_seconds or missing."""
        if self.last_heartbeat_at is None:
            return True
        from datetime import timezone
        current_time = now or datetime.now(timezone.utc)
        if self.last_heartbeat_at.tzinfo is None:
            # Handle naive datetime
            delta = (current_time.replace(tzinfo=None) - self.last_heartbeat_at).total_seconds()
        else:
            delta = (current_time - self.last_heartbeat_at).total_seconds()
        return delta > threshold_seconds

    def __repr__(self) -> str:
        return f"<Agent id={self.id} name='{self.name}' status='{self.status}' current_call={self.current_call_id}>"
