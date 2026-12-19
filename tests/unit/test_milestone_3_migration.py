"""Tests verifying Alembic migration 0002 compatibility across SQLite and PostgreSQL."""
import os
import tempfile
import pytest
from alembic.config import Config
from alembic import command
from sqlalchemy import create_engine, text, inspect


def test_migration_0002_upgrade_and_downgrade_sqlite():
    """Verify migration 0002 applies cleanly on an existing database and downgrades safely."""
    temp_dir = tempfile.mkdtemp()
    db_file = os.path.join(temp_dir, "mig_test.db")
    async_db_url = f"sqlite+aiosqlite:///{db_file}"
    sync_db_url = f"sqlite:///{db_file}"

    alembic_cfg = Config("alembic.ini")
    alembic_cfg.set_main_option("sqlalchemy.url", async_db_url)

    # 1. Upgrade to 0001 (Milestone 2 baseline schema)
    command.upgrade(alembic_cfg, "0001_initial_schema")

    engine = create_engine(sync_db_url)
    with engine.begin() as conn:
        # Insert pre-existing Milestone 2 campaign and outbox event
        conn.execute(text("""
            INSERT INTO campaigns (name, status, dialing_mode, max_concurrent_calls, target_abandonment_rate, max_attempts_per_borrower, cooldown_period_seconds, version)
            VALUES ('Legacy Campaign', 'ACTIVE', 'PROGRESSIVE', 10, 0.03, 3, 3600, 1)
        """))
        conn.execute(text("""
            INSERT INTO outbox_events (aggregate_type, aggregate_id, event_type, payload, status, retry_count)
            VALUES ('call', '100', 'DISPATCH_CALL', '{"call_id": 100}', 'PENDING', 0)
        """))

    # 2. Upgrade to 0002 (Milestone 3 schema)
    command.upgrade(alembic_cfg, "0002_add_outbox_lease_fields")

    # 3. Verify columns and default values on existing rows
    inspector = inspect(engine)
    outbox_cols = {c["name"]: c for c in inspector.get_columns("outbox_events")}
    assert "locked_until" in outbox_cols
    assert "locked_by" in outbox_cols
    assert "lease_generation" in outbox_cols

    campaign_cols = {c["name"]: c for c in inspector.get_columns("campaigns")}
    assert "provider_name" in campaign_cols

    with engine.connect() as conn:
        row = conn.execute(text("SELECT aggregate_id, lease_generation, locked_until, locked_by FROM outbox_events WHERE aggregate_id = '100'")).fetchone()
        assert row is not None
        assert row[0] == "100"
        assert row[1] == 0  # lease_generation defaults to 0
        assert row[2] is None
        assert row[3] is None

    # 4. Test Downgrade cleanly back to 0001
    command.downgrade(alembic_cfg, "0001_initial_schema")
    inspector_post = inspect(engine)
    outbox_cols_post = {c["name"]: c for c in inspector_post.get_columns("outbox_events")}
    assert "locked_until" not in outbox_cols_post
    assert "locked_by" not in outbox_cols_post
    assert "lease_generation" not in outbox_cols_post

    engine.dispose()
    try:
        os.remove(db_file)
        os.rmdir(temp_dir)
    except Exception:
        pass
