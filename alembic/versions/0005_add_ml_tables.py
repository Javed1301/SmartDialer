"""Add ml_predictions and ml_model_runs tables for Day 3 ML pipeline

Revision ID: 0005_add_ml_tables
Revises: 0004_add_supervisory_alerts_table
Create Date: 2026-12-20 02:10:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0005_add_ml_tables"
down_revision: Union[str, None] = "0004_add_supervisory_alerts_table"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "ml_predictions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("campaign_id", sa.Integer(), nullable=False),
        sa.Column("call_id", sa.Integer(), nullable=True),
        sa.Column("model_version", sa.String(length=64), nullable=False),
        sa.Column("predicted_prob", sa.Float(), nullable=False),
        sa.Column("ewma_prob", sa.Float(), nullable=False),
        sa.Column("used_source", sa.String(length=32), nullable=False),
        sa.Column("fallback_reason", sa.String(length=128), nullable=True),
        sa.Column("features_json", sa.Text(), nullable=False),
        sa.Column("actual_answered", sa.Boolean(), nullable=True),
        sa.Column("outcome_recorded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.ForeignKeyConstraint(["campaign_id"], ["campaigns.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["call_id"], ["calls.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_ml_predictions_campaign_id", "ml_predictions", ["campaign_id"])
    op.create_index("ix_ml_predictions_call_id", "ml_predictions", ["call_id"])
    op.create_index("ix_ml_predictions_used_source", "ml_predictions", ["used_source"])
    op.create_index("ix_ml_predictions_actual_answered", "ml_predictions", ["actual_answered"])
    op.create_index("idx_ml_predictions_campaign_created", "ml_predictions", ["campaign_id", "created_at"])
    op.create_index("idx_ml_predictions_source_outcome", "ml_predictions", ["used_source", "actual_answered"])

    op.create_table(
        "ml_model_runs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("model_version", sa.String(length=64), nullable=False),
        sa.Column("algorithm", sa.String(length=64), nullable=False),
        sa.Column("is_synthetic_data", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("train_rows", sa.Integer(), nullable=False),
        sa.Column("val_rows", sa.Integer(), nullable=False),
        sa.Column("roc_auc", sa.Float(), nullable=False),
        sa.Column("brier_score", sa.Float(), nullable=False),
        sa.Column("ece", sa.Float(), nullable=False),
        sa.Column("precision_at_50", sa.Float(), nullable=False),
        sa.Column("recall_at_50", sa.Float(), nullable=False),
        sa.Column("artifact_path", sa.String(length=256), nullable=False),
        sa.Column("trained_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("model_version"),
    )
    op.create_index("ix_ml_model_runs_model_version", "ml_model_runs", ["model_version"])


def downgrade() -> None:
    op.drop_index("ix_ml_model_runs_model_version", table_name="ml_model_runs")
    op.drop_table("ml_model_runs")

    op.drop_index("idx_ml_predictions_source_outcome", table_name="ml_predictions")
    op.drop_index("idx_ml_predictions_campaign_created", table_name="ml_predictions")
    op.drop_index("ix_ml_predictions_actual_answered", table_name="ml_predictions")
    op.drop_index("ix_ml_predictions_used_source", table_name="ml_predictions")
    op.drop_index("ix_ml_predictions_call_id", table_name="ml_predictions")
    op.drop_index("ix_ml_predictions_campaign_id", table_name="ml_predictions")
    op.drop_table("ml_predictions")
