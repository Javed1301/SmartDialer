"""Add supervisory_alerts table for Milestone 6 audit and anomaly tracking

Revision ID: 0004_add_supervisory_alerts_table
Revises: 0003_add_event_processing_and_recovery_fields
Create Date: 2026-11-25 01:15:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0004_add_supervisory_alerts_table'
down_revision: Union[str, None] = '0003_add_event_processing_and_recovery_fields'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'supervisory_alerts',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('alert_id', sa.String(length=64), nullable=False),
        sa.Column('campaign_id', sa.Integer(), nullable=True),
        sa.Column('source_agent', sa.String(length=64), nullable=False),
        sa.Column('anomaly_type', sa.String(length=64), nullable=False),
        sa.Column('severity', sa.String(length=16), nullable=False),
        sa.Column('summary', sa.String(length=256), nullable=False),
        sa.Column('evidence', sa.Text(), nullable=False),
        sa.Column('detected_at', sa.DateTime(timezone=True), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('correlation_id', sa.String(length=64), nullable=False),
        sa.Column('status', sa.String(length=32), server_default='ACTIVE', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.ForeignKeyConstraint(['campaign_id'], ['campaigns.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_supervisory_alerts_alert_id', 'supervisory_alerts', ['alert_id'], unique=True)
    op.create_index('ix_supervisory_alerts_campaign_id', 'supervisory_alerts', ['campaign_id'], unique=False)
    op.create_index('ix_supervisory_alerts_anomaly_type', 'supervisory_alerts', ['anomaly_type'], unique=False)
    op.create_index('ix_supervisory_alerts_detected_at', 'supervisory_alerts', ['detected_at'], unique=False)
    op.create_index('ix_supervisory_alerts_correlation_id', 'supervisory_alerts', ['correlation_id'], unique=False)
    op.create_index('ix_supervisory_alerts_status', 'supervisory_alerts', ['status'], unique=False)
    op.create_index(
        'idx_supervisory_alerts_campaign_anomaly_status',
        'supervisory_alerts',
        ['campaign_id', 'anomaly_type', 'status'],
        unique=False,
    )
    op.create_index(
        'idx_supervisory_alerts_status_detected',
        'supervisory_alerts',
        ['status', 'detected_at'],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index('idx_supervisory_alerts_status_detected', table_name='supervisory_alerts')
    op.drop_index('idx_supervisory_alerts_campaign_anomaly_status', table_name='supervisory_alerts')
    op.drop_index('ix_supervisory_alerts_status', table_name='supervisory_alerts')
    op.drop_index('ix_supervisory_alerts_correlation_id', table_name='supervisory_alerts')
    op.drop_index('ix_supervisory_alerts_detected_at', table_name='supervisory_alerts')
    op.drop_index('ix_supervisory_alerts_anomaly_type', table_name='supervisory_alerts')
    op.drop_index('ix_supervisory_alerts_campaign_id', table_name='supervisory_alerts')
    op.drop_index('ix_supervisory_alerts_alert_id', table_name='supervisory_alerts')
    op.drop_table('supervisory_alerts')
