"""Migration 0004: model-less ``provider_test`` ledger rows (M2 Batch 6)."""

from __future__ import annotations

import sqlite3

import pytest
from alembic import command

from app import cli
from app.db.backup import verify_backup
from app.db.engine import connect_raw
from app.db.schema import alembic_config, current_revision, ensure_database, head_revision
from tests.test_ai_schema import NOW, insert_usage, seed_registry


def _indexes(connection: sqlite3.Connection) -> set[str]:
    return {row[0] for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='ai_usage' AND name NOT LIKE 'sqlite_%'")}


def _usage_rows(connection: sqlite3.Connection) -> list[tuple]:
    return connection.execute("SELECT * FROM ai_usage ORDER BY id").fetchall()


def test_upgrade_from_0003_preserves_usage_rows_indexes_and_writes_a_backup(layout, settings):
    path = layout.database_path
    command.upgrade(alembic_config(path), "0003")
    connection = sqlite3.connect(path)
    seed_registry(connection)
    connection.execute(
        "INSERT INTO jobs (id, type, status, retry_policy, created_at) VALUES ('job-keep', 'demo.no_retry', 'queued', 'fail', ?)",
        (NOW,))
    insert_usage(connection, usage_id="attempt-1", idempotency_key="idem-1", job_id="job-keep")
    insert_usage(connection, usage_id="attempt-2", idempotency_key="idem-2", outcome="succeeded",
                 completed_at=NOW, input_tokens=10, output_tokens=5, usage_source="provider_reported",
                 cost_nano_units=1234, currency="USD", cost_source="provider_reported")
    connection.commit()
    before_rows, before_indexes = _usage_rows(connection), _indexes(connection)
    connection.close()

    assert cli.main(["db", "upgrade"]) == 0
    assert current_revision(path) == head_revision()
    (backup,) = layout.folder("backups").glob("*.sqlite")
    assert verify_backup(backup).revision == "0003"

    connection = connect_raw(path)
    try:
        assert _usage_rows(connection) == before_rows
        assert _indexes(connection) == before_indexes
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        columns = {row[1]: row for row in connection.execute("PRAGMA table_info(ai_usage)")}
        assert columns["model_id"][3] == 0 and columns["provider_id"][3] == 1  # notnull flags
    finally:
        connection.close()


def test_model_is_required_except_for_provider_tests_and_foreign_keys_still_hold(layout):
    ensure_database(layout.database_path)
    connection = connect_raw(layout.database_path)
    try:
        seed_registry(connection)
        insert_usage(connection, usage_id="probe-1", idempotency_key="probe-1", model_id=None, purpose="provider_test")
        connection.commit()
        with pytest.raises(sqlite3.IntegrityError, match="model_required_except_provider_test"):
            insert_usage(connection, usage_id="gen-1", idempotency_key="gen-1", model_id=None, purpose="script_draft")
        connection.rollback()
        with pytest.raises(sqlite3.IntegrityError):  # provider stays required
            insert_usage(connection, usage_id="probe-2", idempotency_key="probe-2", model_id=None,
                         provider_id=None, purpose="provider_test")
        connection.rollback()
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            insert_usage(connection, usage_id="gen-2", idempotency_key="gen-2", model_id="no-such-model")
        connection.rollback()
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            insert_usage(connection, usage_id="probe-3", idempotency_key="probe-3", model_id=None,
                         provider_id="no-such-provider", purpose="provider_test")
        connection.rollback()
        # A provider test may still name a model (not required, not forbidden).
        insert_usage(connection, usage_id="probe-4", idempotency_key="probe-4", purpose="provider_test")
        connection.commit()
    finally:
        connection.close()


def test_downgrade_refuses_while_model_less_rows_exist_and_succeeds_without_them(layout):
    path = layout.database_path
    ensure_database(path)
    connection = connect_raw(path)
    seed_registry(connection)
    insert_usage(connection, usage_id="gen-1", idempotency_key="gen-1")
    insert_usage(connection, usage_id="probe-1", idempotency_key="probe-1", model_id=None, purpose="provider_test")
    connection.commit()
    connection.close()

    with pytest.raises(RuntimeError, match="model-less provider_test"):
        command.downgrade(alembic_config(path), "0003")
    assert current_revision(path) == head_revision()

    connection = connect_raw(path)
    assert len(_usage_rows(connection)) == 2  # nothing was deleted
    connection.execute("DELETE FROM ai_usage WHERE id = 'probe-1'")  # test cleanup, not migration behaviour
    connection.commit()
    connection.close()

    command.downgrade(alembic_config(path), "0003")
    connection = sqlite3.connect(path)
    columns = {row[1]: row for row in connection.execute("PRAGMA table_info(ai_usage)")}
    assert columns["model_id"][3] == 1
    assert [row[0] for row in connection.execute("SELECT id FROM ai_usage")] == ["gen-1"]
    connection.close()
    command.upgrade(alembic_config(path), "head")
    assert current_revision(path) == head_revision()
