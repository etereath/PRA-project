from contextlib import closing
import sqlite3

import pytest

from app.repositories import sqlite_runtime_repository as module
from app.repositories.sqlite_runtime_repository import SQLiteRuntimeRepository


def _v19(tmp_path):
    runtime = SQLiteRuntimeRepository(tmp_path / "runtime.sqlite3")
    runtime.init_schema()
    with closing(runtime.connect_write()) as connection, connection:
        connection.execute("DROP TABLE daily_supply_revisions")
        connection.execute("ALTER TABLE order_observation_items DROP COLUMN purchase_sequence")
        connection.execute("DELETE FROM runtime_schema_migrations WHERE schema_version>=20")
        connection.execute("UPDATE inventory_authority_state SET version=7")
    return runtime


def test_v20_migration_is_atomic_repeatable_and_health_detects_missing_protection(tmp_path, monkeypatch):
    runtime = _v19(tmp_path)
    original = module.SCHEMA_V20_SQL
    monkeypatch.setattr(module, "SCHEMA_V20_SQL", (*original, "INVALID SQL"))
    with pytest.raises(sqlite3.DatabaseError):
        runtime.init_schema()
    assert runtime.schema_versions()[-1] == 19
    with closing(runtime.connect_read()) as connection:
        assert not connection.execute("SELECT 1 FROM sqlite_master WHERE name='daily_supply_revisions'").fetchone()
    monkeypatch.setattr(module, "SCHEMA_V20_SQL", original)
    runtime.init_schema()
    runtime.init_schema()
    assert runtime.check_schema_health().ok
    with closing(runtime.connect_read()) as connection:
        assert "purchase_sequence" in {row[1] for row in connection.execute("PRAGMA table_info(order_observation_items)")}
    with closing(runtime.connect_write()) as connection, connection:
        assert connection.execute("SELECT version FROM inventory_authority_state").fetchone()[0] == 7
        connection.execute("DROP TRIGGER daily_supply_revisions_no_update")
    assert not runtime.check_schema_health().ok
    runtime.init_schema()
    with closing(runtime.connect_write()) as connection, connection:
        connection.execute("DROP INDEX ux_daily_supply_idempotency")
        connection.execute("CREATE INDEX ux_daily_supply_idempotency ON daily_supply_revisions(created_by,idempotency_key_sha256)")
    assert not runtime.check_schema_health().ok
