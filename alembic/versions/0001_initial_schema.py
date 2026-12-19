"""Initial schema with active-call-per-agent partial unique index

Revision ID: 0001_initial_schema
Revises: 
Create Date: 2026-11-24 20:30:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '0001_initial_schema'
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ACTIVE_CALL_STATUS_SQL = (
    "status IN ('RESERVED', 'INITIATED', 'SUBMISSION_UNKNOWN', 'CANCEL_REQUESTED', 'RECONCILIATION_REQUIRED', "
    "'RECONCILIATION_ESCALATED', 'RINGING', 'ANSWERED', 'BRIDGING', 'CONNECTED')"
)


def upgrade() -> None:
    # campaigns table
    op.create_table(
        'campaigns',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('status', sa.String(length=32), nullable=False),
        sa.Column('dialing_mode', sa.String(length=32), nullable=False),
        sa.Column('max_concurrent_calls', sa.Integer(), nullable=False),
        sa.Column('target_abandonment_rate', sa.Float(), nullable=False),
        sa.Column('max_attempts_per_borrower', sa.Integer(), nullable=False),
        sa.Column('cooldown_period_seconds', sa.Integer(), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_campaigns_name', 'campaigns', ['name'], unique=True)

    # agents table
    op.create_table(
        'agents',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('campaign_id', sa.Integer(), nullable=True),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('status', sa.String(length=32), nullable=False),
        sa.Column('current_call_id', sa.Integer(), nullable=True),
        sa.Column('last_heartbeat_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('reserved_until', sa.DateTime(timezone=True), nullable=True),
        sa.Column('bridge_lease_expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
        sa.ForeignKeyConstraint(['campaign_id'], ['campaigns.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_agents_campaign_id', 'agents', ['campaign_id'], unique=False)
    op.create_index('ix_agents_status', 'agents', ['status'], unique=False)
    op.create_index('ix_agents_current_call_id', 'agents', ['current_call_id'], unique=False)
    op.create_index('idx_agents_status_heartbeat', 'agents', ['status', 'last_heartbeat_at'], unique=False)

    # borrowers table
    op.create_table(
        'borrowers',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('campaign_id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('phone_number', sa.String(length=32), nullable=False),
        sa.Column('status', sa.String(length=32), nullable=False),
        sa.Column('attempt_count', sa.Integer(), nullable=False),
        sa.Column('last_attempt_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('cooldown_until', sa.DateTime(timezone=True), nullable=True),
        sa.Column('reserved_until', sa.DateTime(timezone=True), nullable=True),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
        sa.ForeignKeyConstraint(['campaign_id'], ['campaigns.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_borrowers_campaign_id', 'borrowers', ['campaign_id'], unique=False)
    op.create_index('ix_borrowers_phone_number', 'borrowers', ['phone_number'], unique=False)
    op.create_index('ix_borrowers_status', 'borrowers', ['status'], unique=False)
    op.create_index('idx_borrowers_selection', 'borrowers', ['campaign_id', 'status', 'attempt_count', 'cooldown_until'], unique=False)

    # calls table
    op.create_table(
        'calls',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('campaign_id', sa.Integer(), nullable=False),
        sa.Column('borrower_id', sa.Integer(), nullable=False),
        sa.Column('agent_id', sa.Integer(), nullable=True),
        sa.Column('status', sa.String(length=32), nullable=False),
        sa.Column('provider_name', sa.String(length=64), nullable=True),
        sa.Column('provider_call_id', sa.String(length=128), nullable=True),
        sa.Column('idempotency_key', sa.String(length=128), nullable=False),
        sa.Column('bridge_idempotency_key', sa.String(length=128), nullable=True),
        sa.Column('bridge_lease_expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('dispatched_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('initiated_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('answered_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('failure_reason', sa.String(length=256), nullable=True),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
        sa.ForeignKeyConstraint(['agent_id'], ['agents.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['borrower_id'], ['borrowers.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['campaign_id'], ['campaigns.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_calls_agent_id', 'calls', ['agent_id'], unique=False)
    op.create_index('ix_calls_borrower_id', 'calls', ['borrower_id'], unique=False)
    op.create_index('ix_calls_campaign_id', 'calls', ['campaign_id'], unique=False)
    op.create_index('ix_calls_idempotency_key', 'calls', ['idempotency_key'], unique=True)
    op.create_index('ix_calls_provider_call_id', 'calls', ['provider_call_id'], unique=False)
    op.create_index('ix_calls_status', 'calls', ['status'], unique=False)
    op.create_index('idx_calls_campaign_status', 'calls', ['campaign_id', 'status'], unique=False)

    # CRITICAL: Dual-Database Partial Unique Index for Active Call per Agent
    # Supported identically across SQLite and PostgreSQL
    op.create_index(
        'idx_calls_active_agent',
        'calls',
        ['agent_id'],
        unique=True,
        postgresql_where=sa.text(ACTIVE_CALL_STATUS_SQL),
        sqlite_where=sa.text(ACTIVE_CALL_STATUS_SQL),
    )

    # outbox_events table
    op.create_table(
        'outbox_events',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('aggregate_type', sa.String(length=64), nullable=False),
        sa.Column('aggregate_id', sa.String(length=128), nullable=False),
        sa.Column('event_type', sa.String(length=64), nullable=False),
        sa.Column('payload', sa.Text(), nullable=False),
        sa.Column('status', sa.String(length=32), nullable=False),
        sa.Column('retry_count', sa.Integer(), nullable=False),
        sa.Column('processed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_outbox_events_aggregate_id', 'outbox_events', ['aggregate_id'], unique=False)
    op.create_index('ix_outbox_events_event_type', 'outbox_events', ['event_type'], unique=False)
    op.create_index('ix_outbox_events_status', 'outbox_events', ['status'], unique=False)
    op.create_index('idx_outbox_status_created', 'outbox_events', ['status', 'created_at'], unique=False)

    # provider_events table
    op.create_table(
        'provider_events',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('provider_event_id', sa.String(length=128), nullable=False),
        sa.Column('provider_call_id', sa.String(length=128), nullable=True),
        sa.Column('call_id', sa.Integer(), nullable=True),
        sa.Column('event_type', sa.String(length=64), nullable=False),
        sa.Column('payload', sa.Text(), nullable=True),
        sa.Column('received_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['call_id'], ['calls.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_provider_events_call_id', 'provider_events', ['call_id'], unique=False)
    op.create_index('ix_provider_events_event_type', 'provider_events', ['event_type'], unique=False)
    op.create_index('ix_provider_events_provider_call_id', 'provider_events', ['provider_call_id'], unique=False)
    op.create_index('ix_provider_events_provider_event_id', 'provider_events', ['provider_event_id'], unique=True)

    # safety_decisions table
    op.create_table(
        'safety_decisions',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('campaign_id', sa.Integer(), nullable=False),
        sa.Column('requested_calls', sa.Integer(), nullable=False),
        sa.Column('approved_calls', sa.Integer(), nullable=False),
        sa.Column('decision', sa.String(length=32), nullable=False),
        sa.Column('reason', sa.String(length=256), nullable=False),
        sa.Column('available_agents', sa.Integer(), nullable=False),
        sa.Column('ringing_calls', sa.Integer(), nullable=False),
        sa.Column('metrics_snapshot', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['campaign_id'], ['campaigns.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_safety_decisions_campaign_id', 'safety_decisions', ['campaign_id'], unique=False)
    op.create_index('ix_safety_decisions_created_at', 'safety_decisions', ['created_at'], unique=False)
    op.create_index('idx_safety_decisions_campaign_created', 'safety_decisions', ['campaign_id', 'created_at'], unique=False)

    # pacing_decisions table
    op.create_table(
        'pacing_decisions',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('campaign_id', sa.Integer(), nullable=False),
        sa.Column('proposed_calls', sa.Integer(), nullable=False),
        sa.Column('available_agents', sa.Integer(), nullable=False),
        sa.Column('active_calls', sa.Integer(), nullable=False),
        sa.Column('ewma_answer_rate', sa.Float(), nullable=False),
        sa.Column('ewma_talk_time', sa.Float(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['campaign_id'], ['campaigns.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_pacing_decisions_campaign_id', 'pacing_decisions', ['campaign_id'], unique=False)


def downgrade() -> None:
    op.drop_table('pacing_decisions')
    op.drop_table('safety_decisions')
    op.drop_table('provider_events')
    op.drop_table('outbox_events')
    op.drop_index('idx_calls_active_agent', table_name='calls')
    op.drop_table('calls')
    op.drop_table('borrowers')
    op.drop_table('agents')
    op.drop_table('campaigns')
