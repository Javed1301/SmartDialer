"""
PostgreSQL Partial Unique Index Verification and Integration Test Target.

Fulfills Acceptance Criterion 6 & Milestone 1 Live PostgreSQL Verification:
- Compiles and verifies the PostgreSQL DDL for the active-call-per-agent partial unique index.
- Executes live integration test against PostgreSQL 16 confirming:
  1. Two active calls cannot reference the same agent.
  2. The database engine rejects the conflicting insertion and update.
  3. A terminal call releases the partial unique constraint.
  4. A subsequent valid active call can use that agent.
  5. CANCEL_REQUESTED and reconciliation states (RECONCILIATION_REQUIRED,
     RECONCILIATION_ESCALATED) remain strictly protected by the partial unique index.
"""
import os
import pytest
from sqlalchemy.schema import CreateIndex
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy.exc import IntegrityError
from sqlalchemy import update, select

from smartdialer.domain.models import Base, Campaign, Agent, Borrower, CallRecord
from smartdialer.domain.enums import CallStatus, CampaignStatus, AgentStatus, BorrowerStatus


def test_postgresql_ddl_compilation():
    """
    Verify that SQLAlchemy compiles the exact PostgreSQL partial unique index DDL
    with the required WHERE clause matching the frozen LLD specification.
    """
    call_table = CallRecord.__table__
    active_agent_index = next(
        idx for idx in call_table.indexes if idx.name == "idx_calls_active_agent"
    )

    compiled_ddl = str(CreateIndex(active_agent_index).compile(dialect=postgresql.dialect()))
    normalized_ddl = " ".join(compiled_ddl.split())

    expected_prefix = "CREATE UNIQUE INDEX idx_calls_active_agent ON calls (agent_id)"
    expected_predicate = (
        "WHERE status IN ('RESERVED', 'INITIATED', 'SUBMISSION_UNKNOWN', 'CANCEL_REQUESTED', 'RECONCILIATION_REQUIRED', "
        "'RECONCILIATION_ESCALATED', 'RINGING', 'ANSWERED', 'BRIDGING', 'CONNECTED')"
    )

    assert expected_prefix in normalized_ddl
    assert expected_predicate in normalized_ddl


# Integration Test Target for live PostgreSQL database
POSTGRES_TEST_URL = os.getenv("POSTGRES_TEST_URL")


@pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason=(
        "PostgreSQL integration tests require POSTGRES_TEST_URL environment variable.\n"
        "To run locally with Docker:\n"
        "  docker run -d --name smartdialer-postgres -p 5432:5432 -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=smartdialer_test postgres:16\n"
        "  $env:POSTGRES_TEST_URL = 'postgresql+asyncpg://postgres:postgres@localhost:5432/smartdialer_test'\n"
        "  python -m pytest tests/integration/test_postgresql_constraint.py"
    ),
)
@pytest.mark.asyncio
async def test_postgresql_live_partial_unique_index_enforcement():
    """
    Live verification of the active-call-per-agent partial unique index on real PostgreSQL 16.
    Covers:
    1. Active conflict rejection (insertion & update)
    2. Terminal release & re-acquisition (COMPLETED, FAILED, CANCELLED)
    3. Strict protection during CANCEL_REQUESTED and RECONCILIATION states
    """
    engine = create_async_engine(POSTGRES_TEST_URL, echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    try:
        async with session_factory() as session:
            campaign = Campaign(name="PG Live Test Campaign", status=CampaignStatus.ACTIVE.value)
            session.add(campaign)
            await session.commit()
            await session.refresh(campaign)

            agent = Agent(campaign_id=campaign.id, name="PG Agent 1", status=AgentStatus.AVAILABLE.value)
            borrower = Borrower(campaign_id=campaign.id, name="PG Borrower 1", phone_number="+15559876543")
            session.add_all([agent, borrower])
            await session.commit()
            await session.refresh(agent)
            await session.refresh(borrower)
            agent_id = agent.id
            borrower_id = borrower.id
            campaign_id = campaign.id

            # -----------------------------------------------------------------
            # 1 & 2: Two active calls cannot reference the same agent;
            #        The database rejects the conflicting insertion/update.
            # -----------------------------------------------------------------
            call1 = CallRecord(
                campaign_id=campaign_id,
                borrower_id=borrower_id,
                agent_id=agent_id,
                status=CallStatus.RINGING.value,
                idempotency_key="pg_call_1_ringing",
            )
            session.add(call1)
            await session.commit()
            call1_id = call1.id

            # Conflicting insertion with same agent_id while Call 1 is RINGING
            call2_conflict = CallRecord(
                campaign_id=campaign_id,
                borrower_id=borrower_id,
                agent_id=agent_id,
                status=CallStatus.BRIDGING.value,
                idempotency_key="pg_call_2_conflict_insert",
            )
            session.add(call2_conflict)
            with pytest.raises(IntegrityError) as exc_info:
                await session.commit()
            assert "idx_calls_active_agent" in str(exc_info.value)
            await session.rollback()

            # Conflicting update: existing unassigned call updated to active with occupied agent
            call_unassigned = CallRecord(
                campaign_id=campaign_id,
                borrower_id=borrower_id,
                agent_id=None,
                status=CallStatus.QUEUED.value,
                idempotency_key="pg_call_unassigned",
            )
            session.add(call_unassigned)
            await session.commit()
            call_unassigned_id = call_unassigned.id

            # Attempt update to RESERVED with agent_id
            with pytest.raises(IntegrityError) as exc_info:
                await session.execute(
                    update(CallRecord)
                    .where(CallRecord.id == call_unassigned_id)
                    .values(status=CallStatus.RESERVED.value, agent_id=agent_id)
                )
                await session.commit()
            assert "idx_calls_active_agent" in str(exc_info.value)
            await session.rollback()

            # -----------------------------------------------------------------
            # 3 & 4: Terminal call releases the constraint; subsequent valid call succeeds.
            # -----------------------------------------------------------------
            await session.execute(
                update(CallRecord)
                .where(CallRecord.id == call1_id)
                .values(status=CallStatus.COMPLETED.value)
            )
            await session.commit()

            # Now Call 2 can bind to agent_id
            call2 = CallRecord(
                campaign_id=campaign_id,
                borrower_id=borrower_id,
                agent_id=agent_id,
                status=CallStatus.RESERVED.value,
                idempotency_key="pg_call_2_success",
            )
            session.add(call2)
            await session.commit()
            call2_id = call2.id
            assert call2_id is not None

            # Terminal FAILED release
            await session.execute(
                update(CallRecord)
                .where(CallRecord.id == call2_id)
                .values(status=CallStatus.FAILED.value)
            )
            await session.commit()

            # Call 3 can bind
            call3 = CallRecord(
                campaign_id=campaign_id,
                borrower_id=borrower_id,
                agent_id=agent_id,
                status=CallStatus.INITIATED.value,
                idempotency_key="pg_call_3_success",
            )
            session.add(call3)
            await session.commit()
            call3_id = call3.id
            assert call3_id is not None

            # Terminal CANCELLED release
            await session.execute(
                update(CallRecord)
                .where(CallRecord.id == call3_id)
                .values(status=CallStatus.CANCELLED.value)
            )
            await session.commit()

            # -----------------------------------------------------------------
            # 5: CANCEL_REQUESTED and reconciliation states remain protected.
            # -----------------------------------------------------------------
            # Test CANCEL_REQUESTED protection
            call4 = CallRecord(
                campaign_id=campaign_id,
                borrower_id=borrower_id,
                agent_id=agent_id,
                status=CallStatus.CANCEL_REQUESTED.value,
                idempotency_key="pg_call_4_cancel_requested",
            )
            session.add(call4)
            await session.commit()
            call4_id = call4.id

            conflict_during_cancel_req = CallRecord(
                campaign_id=campaign_id,
                borrower_id=borrower_id,
                agent_id=agent_id,
                status=CallStatus.RINGING.value,
                idempotency_key="pg_conflict_during_cancel_req",
            )
            session.add(conflict_during_cancel_req)
            with pytest.raises(IntegrityError) as exc_info:
                await session.commit()
            assert "idx_calls_active_agent" in str(exc_info.value)
            await session.rollback()

            # Test RECONCILIATION_REQUIRED protection
            await session.execute(
                update(CallRecord)
                .where(CallRecord.id == call4_id)
                .values(status=CallStatus.RECONCILIATION_REQUIRED.value)
            )
            await session.commit()

            conflict_during_recon = CallRecord(
                campaign_id=campaign_id,
                borrower_id=borrower_id,
                agent_id=agent_id,
                status=CallStatus.RINGING.value,
                idempotency_key="pg_conflict_during_recon",
            )
            session.add(conflict_during_recon)
            with pytest.raises(IntegrityError) as exc_info:
                await session.commit()
            assert "idx_calls_active_agent" in str(exc_info.value)
            await session.rollback()

            # Test RECONCILIATION_ESCALATED protection
            await session.execute(
                update(CallRecord)
                .where(CallRecord.id == call4_id)
                .values(status=CallStatus.RECONCILIATION_ESCALATED.value)
            )
            await session.commit()

            conflict_during_escalated = CallRecord(
                campaign_id=campaign_id,
                borrower_id=borrower_id,
                agent_id=agent_id,
                status=CallStatus.RINGING.value,
                idempotency_key="pg_conflict_during_escalated",
            )
            session.add(conflict_during_escalated)
            with pytest.raises(IntegrityError) as exc_info:
                await session.commit()
            assert "idx_calls_active_agent" in str(exc_info.value)
            await session.rollback()

            # Finally, authoritative CANCELLED releases the constraint
            await session.execute(
                update(CallRecord)
                .where(CallRecord.id == call4_id)
                .values(status=CallStatus.CANCELLED.value)
            )
            await session.commit()

            final_valid_call = CallRecord(
                campaign_id=campaign_id,
                borrower_id=borrower_id,
                agent_id=agent_id,
                status=CallStatus.RINGING.value,
                idempotency_key="pg_final_valid_call",
            )
            session.add(final_valid_call)
            await session.commit()
            assert final_valid_call.id is not None

    finally:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()
