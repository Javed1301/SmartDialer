"""Domain models for LangGraph agent investigations, checkpoints, and HITL approvals."""
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from smartdialer.domain.models.base import Base, TimestampMixin, utc_now


class AgentInvestigationRecord(Base, TimestampMixin):
    """Persists bounded LangGraph investigation reports and observability metadata."""

    __tablename__ = "agent_investigations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    investigation_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    thread_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    campaign_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=True, index=True
    )
    trigger_type: Mapped[str] = mapped_column(String(32), default="MANUAL", nullable=False)  # MANUAL | SCHEDULED
    mode: Mapped[str] = mapped_column(String(32), nullable=False)  # LLM | DETERMINISTIC_FALLBACK
    model_name: Mapped[str] = mapped_column(String(64), nullable=False)
    langfuse_trace_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    risk_level: Mapped[str] = mapped_column(String(16), nullable=False, index=True)  # LOW | MEDIUM | HIGH | CRITICAL
    disposition: Mapped[str] = mapped_column(String(32), nullable=False, index=True)  # AUTO_TRIAGED | ESCALATED_HITL
    summary: Mapped[str] = mapped_column(String(512), nullable=False)
    root_cause: Mapped[str] = mapped_column(Text, nullable=False)
    recommended_action: Mapped[str] = mapped_column(String(512), nullable=False)
    referenced_call_ids_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    confidence: Mapped[float] = mapped_column(Float, default=0.8, nullable=False)
    structured_report_json: Mapped[str] = mapped_column(Text, nullable=False)
    latency_ms: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    token_usage_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)

    __table_args__ = (
        Index("idx_agent_inv_campaign_created", "campaign_id", "created_at"),
        Index("idx_agent_inv_thread_created", "thread_id", "created_at"),
    )


class AgentCheckpointRecord(Base, TimestampMixin):
    """Lightweight SQLAlchemy checkpoint store preserving LangGraph thread context."""

    __tablename__ = "agent_checkpoints"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    thread_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    checkpoint_id: Mapped[str] = mapped_column(String(64), nullable=False)
    state_json: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        UniqueConstraint("thread_id", "checkpoint_id", name="uq_agent_checkpoint_thread_id"),
    )


class ApprovalRequestRecord(Base, TimestampMixin):
    """Persistent Human-in-the-Loop (HITL) escalation & decision audit trail."""

    __tablename__ = "approval_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    approval_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    investigation_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("agent_investigations.investigation_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    campaign_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=True, index=True
    )
    call_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("calls.id", ondelete="SET NULL"), nullable=True, index=True
    )
    risk_level: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    action_type: Mapped[str] = mapped_column(String(64), nullable=False)
    proposed_payload_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="PENDING", nullable=False, index=True)
    decided_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    decision_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    decided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    feedback_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    __table_args__ = (
        Index("idx_approval_status_created", "status", "created_at"),
    )
