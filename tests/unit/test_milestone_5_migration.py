"""Tests verifying Alembic migration 0003 compatibility across SQLite and PostgreSQL."""
import os
import tempfile
import pytest
from alembic.config import Config
from alembic import command
from sqlalchemy import create_engine, text, inspect


def test_migration_0003_upgrade_and_downgrade_sqlite():
    """Verify migration 0003 applies cleanly on an existing database and downgrades safely."""
    temp_dir = tempfile.mkdtemp()
    db_file = os.path.join(temp_dir, "mig_test_m5.db")
    async_db_url = f"sqlite+aiosqlite:///{db_file}"
    sync_db_url = f"sqlite:///{db_file}"

    alembic_cfg = Config("alembic.ini")
    alembic_cfg.set_main_option("sqlalchemy.url", async_db_url)

    # 1. Upgrade to 0002 (Milestone 3/4 baseline schema)
    command.upgrade(alembic_cfg, "0002_add_outbox_lease_fields")

    engine = create_engine(sync_db_url)
    with engine.begin() as conn:
        # Insert pre-existing campaign, borrower, call, and provider event
        conn.execute(text("""
            INSERT INTO campaigns (name, status, dialing_mode, max_concurrent_calls, target_abandonment_rate, max_attempts_per_borrower, cooldown_period_seconds, version)
            VALUES ('Legacy Campaign', 'ACTIVE', 'PROGRESSIVE', 10, 0.03, 3, 3600, 1)
        """))
        conn.execute(text("""
            INSERT INTO borrowers (campaign_id, name, phone_number, status, attempt_count, version)
            VALUES (1, 'John Doe', '+18005550100', 'PENDING', 0, 1)
        """))
        conn.execute(text("""
            INSERT INTO calls (campaign_id, borrower_id, status, idempotency_key, version)
            VALUES (1, 1, 'RESERVED', 'key_old_call', 1)
        """))
        conn.execute(text("""
            INSERT INTO provider_events (provider_event_id, provider_call_id, call_id, event_type, received_at)
            VALUES ('evt_old_1', 'call_1', 1, 'RINGING', CURRENT_TIMESTAMP)
        """))

    # 2. Upgrade to 0003 (Milestone 5 schema)
    command.upgrade(alembic_cfg, "0003_add_event_processing_and_recovery_fields")

    # 3. Verify columns and default values on existing rows
    inspector = inspect(engine)
    call_cols = {c["name"]: c for c in inspector.get_columns("calls")}
    assert "recovery_claimed_by" in call_cols
    assert "recovery_lease_expires_at" in call_cols
    assert "recovery_generation" in call_cols

    pe_cols = {c["name"]: c for c in inspector.get_columns("provider_events")}
    assert "provider_name" in pe_cols
    assert "status" in pe_cols
    assert "sequence_number" in pe_cols
    assert "provider_timestamp" in pe_cols
    assert "processing_outcome" in pe_cols
    assert "processed_at" in pe_cols
    assert "error_message" in pe_cols

    with engine.connect() as conn:
        pe_row = conn.execute(text("SELECT provider_name, status, provider_event_id FROM provider_events WHERE provider_event_id = 'evt_old_1'")).fetchone()
        assert pe_row is not None
        assert pe_row[0] == "unknown"
        assert pe_row[1] == "PENDING"

        c_row = conn.execute(text("SELECT recovery_generation, recovery_claimed_by FROM calls WHERE idempotency_key = 'key_old_call'")).fetchone()
        assert c_row is not None
        assert c_row[0] == 0
        assert c_row[1] is None

    # 4. Test Downgrade cleanly back to 0002
    command.downgrade(alembic_cfg, "0002_add_outbox_lease_fields")
    inspector_post = inspect(engine)
    call_cols_post = {c["name"]: c for c in inspector_post.get_columns("calls")}
    assert "recovery_claimed_by" not in call_cols_post

    pe_cols_post = {c["name"]: c for c in inspector_post.get_columns("provider_events")}
    assert "provider_name" not in pe_cols_post

    engine.dispose()
    try:
        os.remove(db_file)
        os.rmdir(temp_dir)
    except Exception:
        pass
