"""Tests verifying Alembic migration 0004 compatibility on SQLite."""
import os
import tempfile
import pytest
from alembic.config import Config
from alembic import command
from sqlalchemy import create_engine, inspect, text


def test_migration_0004_upgrade_and_downgrade_sqlite():
    """Verify migration 0004 creates supervisory_alerts table cleanly and downgrades safely."""
    temp_dir = tempfile.mkdtemp()
    db_file = os.path.join(temp_dir, "mig_test_m6.db")
    async_db_url = f"sqlite+aiosqlite:///{db_file}"
    sync_db_url = f"sqlite:///{db_file}"

    alembic_cfg = Config("alembic.ini")
    alembic_cfg.set_main_option("sqlalchemy.url", async_db_url)

    # 1. Upgrade to 0003 (Milestone 5 baseline)
    command.upgrade(alembic_cfg, "0003_add_event_processing_and_recovery_fields")

    engine = create_engine(sync_db_url)
    inspector_before = inspect(engine)
    assert "supervisory_alerts" not in inspector_before.get_table_names()

    # 2. Upgrade to 0004 (Milestone 6 schema)
    command.upgrade(alembic_cfg, "0004_add_supervisory_alerts_table")

    # 3. Verify supervisory_alerts table, columns, and indexes
    inspector_after = inspect(engine)
    assert "supervisory_alerts" in inspector_after.get_table_names()

    cols = {c["name"]: c for c in inspector_after.get_columns("supervisory_alerts")}
    assert "alert_id" in cols
    assert "campaign_id" in cols
    assert "source_agent" in cols
    assert "anomaly_type" in cols
    assert "severity" in cols
    assert "summary" in cols
    assert "evidence" in cols
    assert "detected_at" in cols
    assert "correlation_id" in cols
    assert "status" in cols

    indexes = {idx["name"]: idx for idx in inspector_after.get_indexes("supervisory_alerts")}
    assert "idx_supervisory_alerts_campaign_anomaly_status" in indexes
    assert "idx_supervisory_alerts_status_detected" in indexes

    # Verify insertion into supervisory_alerts
    with engine.begin() as conn:
        conn.execute(
            text("""
                INSERT INTO supervisory_alerts (
                    alert_id, source_agent, anomaly_type, severity, summary, evidence, correlation_id, status
                ) VALUES (
                    'alt_test_001', 'ProviderHealthAgent', 'CIRCUIT_BREAKER_OPEN', 'CRITICAL',
                    'Carrier circuit open', '{"failures": 5}', 'corr_001', 'ACTIVE'
                )
            """)
        )
        res = conn.execute(text("SELECT count(*) FROM supervisory_alerts WHERE status = 'ACTIVE'")).scalar_one()
        assert res == 1

    # 4. Downgrade back to 0003
    command.downgrade(alembic_cfg, "0003_add_event_processing_and_recovery_fields")
    inspector_downgrade = inspect(engine)
    assert "supervisory_alerts" not in inspector_downgrade.get_table_names()
