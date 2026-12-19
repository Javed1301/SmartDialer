"""Add agent_investigations, agent_checkpoints, and approval_requests tables

Revision ID: 0006_add_agent_hitl_tables
Revises: 0005_add_ml_tables
Create Date: 2026-12-20 02:30:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0006_add_agent_hitl_tables"
down_revision: Union[str, None] = "0005_add_ml_tables"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "agent_investigations",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("investigation_id", sa.String(length=64), nullable=False),
        sa.Column("thread_id", sa.String(length=128), nullable=False),
        sa.Column("campaign_id", sa.Integer(), nullable=True),
        sa.Column("trigger_type", sa.String(length=32), nullable=False, server_default="MANUAL"),
        sa.Column("mode", sa.String(length=32), nullable=False),
        sa.Column("model_name", sa.String(length=64), nullable=False),
        sa.Column("langfuse_trace_id", sa.String(length=128), nullable=True),
        sa.Column("risk_level", sa.String(length=16), nullable=False),
        sa.Column("disposition", sa.String(length=32), nullable=False),
        sa.Column("summary", sa.String(length=512), nullable=False),
        sa.Column("root_cause", sa.Text(), nullable=False),
        sa.Column("recommended_action", sa.String(length=512), nullable=False),
        sa.Column("referenced_call_ids_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="0.8"),
        sa.Column("structured_report_json", sa.Text(), nullable=False),
        sa.Column("latency_ms", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("token_usage_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.ForeignKeyConstraint(["campaign_id"], ["campaigns.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("investigation_id"),
    )
    op.create_index("ix_agent_investigations_investigation_id", "agent_investigations", ["investigation_id"])
    op.create_index("ix_agent_investigations_thread_id", "agent_investigations", ["thread_id"])
    op.create_index("ix_agent_investigations_campaign_id", "agent_investigations", ["campaign_id"])
    op.create_index("ix_agent_investigations_risk_level", "agent_investigations", ["risk_level"])
    op.create_index("ix_agent_investigations_disposition", "agent_investigations", ["disposition"])
    op.create_index("idx_agent_inv_campaign_created", "agent_investigations", ["campaign_id", "created_at"])
    op.create_index("idx_agent_inv_thread_created", "agent_investigations", ["thread_id", "created_at"])

    op.create_table(
        "agent_checkpoints",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("thread_id", sa.String(length=128), nullable=False),
        sa.Column("checkpoint_id", sa.String(length=64), nullable=False),
        sa.Column("state_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("thread_id", "checkpoint_id", name="uq_agent_checkpoint_thread_id"),
    )
    op.create_index("ix_agent_checkpoints_thread_id", "agent_checkpoints", ["thread_id"])

    op.create_table(
        "approval_requests",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("approval_id", sa.String(length=64), nullable=False),
        sa.Column("investigation_id", sa.String(length=64), nullable=False),
        sa.Column("campaign_id", sa.Integer(), nullable=True),
        sa.Column("call_id", sa.Integer(), nullable=True),
        sa.Column("risk_level", sa.String(length=16), nullable=False),
        sa.Column("action_type", sa.String(length=64), nullable=False),
        sa.Column("proposed_payload_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="PENDING"),
        sa.Column("decided_by", sa.String(length=128), nullable=True),
        sa.Column("decision_note", sa.Text(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("feedback_score", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.ForeignKeyConstraint(["investigation_id"], ["agent_investigations.investigation_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["campaign_id"], ["campaigns.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["call_id"], ["calls.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("approval_id"),
    )
    op.create_index("ix_approval_requests_approval_id", "approval_requests", ["approval_id"])
    op.create_index("ix_approval_requests_investigation_id", "approval_requests", ["investigation_id"])
    op.create_index("ix_approval_requests_campaign_id", "approval_requests", ["campaign_id"])
    op.create_index("ix_approval_requests_call_id", "approval_requests", ["call_id"])
    op.create_index("ix_approval_requests_risk_level", "approval_requests", ["risk_level"])
    op.create_index("ix_approval_requests_status", "approval_requests", ["status"])
    op.create_index("idx_approval_status_created", "approval_requests", ["status", "created_at"])


def downgrade() -> None:
    op.drop_index("idx_approval_status_created", table_name="approval_requests")
    op.drop_index("ix_approval_requests_status", table_name="approval_requests")
    op.drop_index("ix_approval_requests_risk_level", table_name="approval_requests")
    op.drop_index("ix_approval_requests_call_id", table_name="approval_requests")
    op.drop_index("ix_approval_requests_campaign_id", table_name="approval_requests")
    op.drop_index("ix_approval_requests_investigation_id", table_name="approval_requests")
    op.drop_index("ix_approval_requests_approval_id", table_name="approval_requests")
    op.drop_table("approval_requests")

    op.drop_index("ix_agent_checkpoints_thread_id", table_name="agent_checkpoints")
    op.drop_table("agent_checkpoints")

    op.drop_index("idx_agent_inv_thread_created", table_name="agent_investigations")
    op.drop_index("idx_agent_inv_campaign_created", table_name="agent_investigations")
    op.drop_index("ix_agent_investigations_disposition", table_name="agent_investigations")
    op.drop_index("ix_agent_investigations_risk_level", table_name="agent_investigations")
    op.drop_index("ix_agent_investigations_campaign_id", table_name="agent_investigations")
    op.drop_index("ix_agent_investigations_thread_id", table_name="agent_investigations")
    op.drop_index("ix_agent_investigations_investigation_id", table_name="agent_investigations")
    op.drop_table("agent_investigations")
