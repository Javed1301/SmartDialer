"""Add event processing status and recovery fencing fields

Revision ID: 0003_add_event_processing_and_recovery_fields
Revises: 0002_add_outbox_lease_fields
Create Date: 2026-11-24 23:45:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0003_add_event_processing_and_recovery_fields'
down_revision: Union[str, None] = '0002_add_outbox_lease_fields'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Update calls table with recovery fencing fields
    with op.batch_alter_table('calls') as batch_op:
        batch_op.add_column(sa.Column('recovery_claimed_by', sa.String(length=128), nullable=True))
        batch_op.add_column(sa.Column('recovery_lease_expires_at', sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column('recovery_generation', sa.Integer(), server_default=sa.text('0'), nullable=False))
        batch_op.create_index('idx_calls_recovery_status', ['status', 'recovery_lease_expires_at'], unique=False)

    # 2. Update provider_events table with provider_name, status, processing fields and composite unique index
    with op.batch_alter_table('provider_events') as batch_op:
        batch_op.add_column(sa.Column('provider_name', sa.String(length=64), server_default='unknown', nullable=False))
        batch_op.add_column(sa.Column('sequence_number', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('provider_timestamp', sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column('status', sa.String(length=32), server_default='PENDING', nullable=False))
        batch_op.add_column(sa.Column('processing_outcome', sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column('processed_at', sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column('error_message', sa.String(length=512), nullable=True))
        batch_op.add_column(sa.Column('locked_until', sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column('locked_by', sa.String(length=128), nullable=True))
        batch_op.add_column(sa.Column('claim_generation', sa.Integer(), server_default=sa.text('0'), nullable=False))
        
        # Replace single-column unique index with composite unique index (provider_name, provider_event_id)
        batch_op.drop_index('ix_provider_events_provider_event_id')
        batch_op.create_index('idx_provider_events_identity', ['provider_name', 'provider_event_id'], unique=True)
        batch_op.create_index('idx_provider_events_status_received', ['status', 'received_at'], unique=False)
        batch_op.create_index('idx_provider_events_status_locked', ['status', 'locked_until'], unique=False)


def downgrade() -> None:
    # 2. Revert provider_events
    with op.batch_alter_table('provider_events') as batch_op:
        batch_op.drop_index('idx_provider_events_status_locked')
        batch_op.drop_index('idx_provider_events_status_received')
        batch_op.drop_index('idx_provider_events_identity')
        batch_op.create_index('ix_provider_events_provider_event_id', ['provider_event_id'], unique=True)
        batch_op.drop_column('claim_generation')
        batch_op.drop_column('locked_by')
        batch_op.drop_column('locked_until')
        batch_op.drop_column('error_message')
        batch_op.drop_column('processed_at')
        batch_op.drop_column('processing_outcome')
        batch_op.drop_column('status')
        batch_op.drop_column('provider_timestamp')
        batch_op.drop_column('sequence_number')
        batch_op.drop_column('provider_name')

    # 1. Revert calls
    with op.batch_alter_table('calls') as batch_op:
        batch_op.drop_index('idx_calls_recovery_status')
        batch_op.drop_column('recovery_generation')
        batch_op.drop_column('recovery_lease_expires_at')
        batch_op.drop_column('recovery_claimed_by')
