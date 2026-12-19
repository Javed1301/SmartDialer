"""Add locked_until and locked_by to outbox_events, provider_name to campaigns

Revision ID: 0002_add_outbox_lease_fields
Revises: 0001_initial_schema
Create Date: 2026-11-24 22:30:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0002_add_outbox_lease_fields'
down_revision: Union[str, None] = '0001_initial_schema'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Add locked_until, locked_by, and lease_generation to outbox_events for bounded dispatcher leases and fencing
    with op.batch_alter_table('outbox_events') as batch_op:
        batch_op.add_column(sa.Column('locked_until', sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column('locked_by', sa.String(length=128), nullable=True))
        batch_op.add_column(sa.Column('lease_generation', sa.Integer(), server_default=sa.text('0'), nullable=False))
        batch_op.create_index('idx_outbox_status_locked', ['status', 'locked_until'], unique=False)

    # Add provider_name to campaigns for telecom provider binding
    with op.batch_alter_table('campaigns') as batch_op:
        batch_op.add_column(sa.Column('provider_name', sa.String(length=64), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('campaigns') as batch_op:
        batch_op.drop_column('provider_name')

    with op.batch_alter_table('outbox_events') as batch_op:
        batch_op.drop_index('idx_outbox_status_locked')
        batch_op.drop_column('lease_generation')
        batch_op.drop_column('locked_by')
        batch_op.drop_column('locked_until')
