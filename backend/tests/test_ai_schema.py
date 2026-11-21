from __future__ import annotations

import sqlite3

import pytest
from alembic import command

from app import cli
from app.db.backup import verify_backup
from app.db.engine import connect_raw
from app.projects.service import public_id_for
from app.db.schema import alembic_config, current_revision, ensure_database, head_revision

NOW = "2026-11-20T00:00:00.000000Z"


def insert_provider(connection: sqlite3.Connection, *, provider_id: str = "gemini", secret_ref: str | None = None):
    connection.execute(
        "INSERT INTO ai_providers "
        "(id, enabled, config_json, secret_ref, created_at, updated_at) VALUES (?, 1, '{}', ?, ?, ?)",
        (provider_id, secret_ref, NOW, NOW),
    )


def insert_model(connection: sqlite3.Connection, *, model_id: str = "gemini-fast", provider_id: str = "gemini",
                 provider_model_id: str = "provider-fast", **values):
    fields = {
        "id": model_id,
        "provider_id": provider_id,
        "provider_model_id": provider_model_id,
        "display_name": "Test model",
        "enabled": 1,
        "availability": "unknown",
        "capabilities_json": '["text_generation"]',
        "metadata_source": "curated",
        **values,
    }
    columns = ", ".join(fields)
    placeholders = ", ".join("?" for _ in fields)
    connection.execute(f"INSERT INTO ai_models ({columns}) VALUES ({placeholders})", tuple(fields.values()))


def insert_usage(connection: sqlite3.Connection, *, usage_id: str = "attempt-1", idempotency_key: str = "idem-1",
                 provider_id: str = "gemini", model_id: str = "gemini-fast", **values):
    fields = {
        "id": usage_id,
        "idempotency_key": idempotency_key,
        "provider_id": provider_id,
        "model_id": model_id,
        "requested_at": NOW,
        "outcome": "started",
        "usage_source": "unavailable",
        "cost_source": "unavailable",
        "purpose": "script_draft",
        "gateway_request_id": "gateway-1",
        **values,
    }
    columns = ", ".join(fields)
    placeholders = ", ".join("?" for _ in fields)
    connection.execute(f"INSERT INTO ai_usage ({columns}) VALUES ({placeholders})", tuple(fields.values()))


def insert_project(connection: sqlite3.Connection, project_id: str) -> None:
    connection.execute(
        "INSERT INTO projects (id, public_id, name, status, origin, version, created_at, updated_at) "
        "VALUES (?, ?, 'Test project', 'active', 'user', 1, ?, ?)", (project_id, public_id_for(project_id), NOW, NOW))


def seed_registry(connection: sqlite3.Connection) -> None:
    insert_provider(connection)
    insert_model(connection)
    connection.commit()


@pytest.fixture
def migrated_db(layout):
    ensure_database(layout.database_path)
    return layout.database_path


def test_0002_upgrade_preserves_m1_data_and_verified_backup(layout, settings):
    path = layout.database_path
    command.upgrade(alembic_config(path), "0002")
    connection = sqlite3.connect(path)
    connection.execute("INSERT INTO settings VALUES ('keep.setting', '\"kept\"', ?)", (NOW,))
    connection.execute(
        "INSERT INTO jobs (id, type, status, retry_policy, created_at) VALUES ('job-keep', 'demo.no_retry', 'queued', 'fail', ?)",
        (NOW,),
    )
    connection.execute(
        "INSERT INTO job_steps (job_id, name, status, started_at) VALUES ('job-keep', 'step-keep', 'running', ?)",
        (NOW,),
    )
    connection.execute(
        "INSERT INTO job_logs (job_id, ts, level, message_redacted) VALUES ('job-keep', ?, 'info', 'preserve')",
        (NOW,),
    )
    connection.commit()
    connection.close()

    assert cli.main(["db", "upgrade"]) == 0
    assert current_revision(path) == head_revision()
    backups = list(layout.folder("backups").glob("*.sqlite"))
    assert len(backups) == 1
    report = verify_backup(backups[0])
    assert report.revision == "0002"

    connection = sqlite3.connect(path)
    assert connection.execute("SELECT value_json FROM settings WHERE key='keep.setting'").fetchone() == ('"kept"',)
    assert connection.execute("SELECT id FROM jobs WHERE id='job-keep'").fetchone() == ("job-keep",)
    assert connection.execute("SELECT name FROM job_steps WHERE job_id='job-keep'").fetchone() == ("step-keep",)
    assert connection.execute("SELECT message_redacted FROM job_logs WHERE job_id='job-keep'").fetchone() == ("preserve",)
    connection.close()


def test_ai_table_schema_is_exactly_four_new_tables(migrated_db):
    connection = sqlite3.connect(migrated_db)
    names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    connection.close()
    assert {"ai_providers", "ai_models", "ai_defaults", "ai_usage"} <= names
    assert not {"ai_events", "ai_queue"} & names  # ``projects`` arrives with M3.0 (migration 0005)


def test_provider_secret_reference_is_unique_opaque_uuid_hex_and_config_json_is_valid(migrated_db):
    connection = connect_raw(migrated_db)
    try:
        insert_provider(connection, secret_ref="a" * 32)
        connection.commit()
        with pytest.raises(sqlite3.IntegrityError):
            insert_provider(connection, provider_id="openrouter", secret_ref="a" * 32)
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO ai_providers (id, enabled, config_json, created_at, updated_at) "
                "VALUES ('bad-json', 1, 'not-json', ?, ?)", (NOW, NOW),
            )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO ai_providers (id, enabled, config_json, secret_ref, created_at, updated_at) "
                "VALUES ('bad-ref', 1, '{}', 'not-an-opaque-id', ?, ?)", (NOW, NOW),
            )
    finally:
        connection.close()


def test_provider_test_state_is_bounded_and_consistent(migrated_db):
    connection = connect_raw(migrated_db)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO ai_providers (id, enabled, config_json, last_test_status, created_at, updated_at) "
                "VALUES ('bad-status', 1, '{}', 'maybe', ?, ?)", (NOW, NOW),
            )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO ai_providers (id, enabled, config_json, last_test_status, created_at, updated_at) "
                "VALUES ('bad-state', 1, '{}', 'succeeded', ?, ?)", (NOW, NOW),
            )
    finally:
        connection.close()


def test_model_catalog_constraints_and_price_metadata_consistency(migrated_db):
    connection = connect_raw(migrated_db)
    try:
        insert_provider(connection)
        insert_model(connection)
        connection.commit()
        with pytest.raises(sqlite3.IntegrityError):
            insert_model(connection, model_id="duplicate", provider_model_id="provider-fast")
        with pytest.raises(sqlite3.IntegrityError):
            insert_model(connection, model_id="negative-limit", provider_model_id="negative", context_limit=-1)
        with pytest.raises(sqlite3.IntegrityError):
            insert_model(connection, model_id="negative-price", provider_model_id="negative-price",
                         input_price_nano_units_per_million=-1, price_currency="USD", price_source="curated",
                         price_effective_at=NOW)
        with pytest.raises(sqlite3.IntegrityError):
            insert_model(connection, model_id="invalid-currency", provider_model_id="invalid-currency",
                         input_price_nano_units_per_million=0, price_currency="usd", price_source="curated",
                         price_effective_at=NOW)
        with pytest.raises(sqlite3.IntegrityError):
            insert_model(connection, model_id="partial-price", provider_model_id="partial-price",
                         input_price_nano_units_per_million=0)
        with pytest.raises(sqlite3.IntegrityError):
            insert_model(connection, model_id="invalid-source", provider_model_id="invalid-source",
                         metadata_source="automatic")
        with pytest.raises(sqlite3.IntegrityError):
            insert_model(connection, model_id="invalid-json", provider_model_id="invalid-json",
                         capabilities_json="bad")
        insert_model(connection, model_id="unknown-price", provider_model_id="unknown-price")
        insert_model(connection, model_id="explicit-zero-price", provider_model_id="zero-price",
                     input_price_nano_units_per_million=0, price_currency="USD", price_source="curated",
                     price_effective_at=NOW)
        connection.commit()
        assert connection.execute(
            "SELECT input_price_nano_units_per_million FROM ai_models WHERE id='unknown-price'"
        ).fetchone() == (None,)
        assert connection.execute(
            "SELECT input_price_nano_units_per_million FROM ai_models WHERE id='explicit-zero-price'"
        ).fetchone() == (0,)
    finally:
        connection.close()


def test_singleton_default_foreign_key_and_usage_ledger_constraints(migrated_db):
    connection = connect_raw(migrated_db)
    try:
        insert_provider(connection)
        insert_model(connection)
        connection.commit()
        connection.execute("INSERT INTO ai_defaults VALUES (1, 'gemini-fast', ?)", (NOW,))
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("INSERT INTO ai_defaults VALUES (2, 'gemini-fast', ?)", (NOW,))
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("INSERT INTO ai_defaults VALUES (1, 'missing-model', ?)", (NOW,))
        connection.execute("DELETE FROM ai_defaults")

        insert_project(connection, "future-project")
        insert_usage(connection, usage_id="unknown-cost", idempotency_key="idem-unknown", project_id="future-project")
        insert_usage(connection, usage_id="zero-cost", idempotency_key="idem-zero", input_tokens=0,
                     usage_source="provider_reported", cost_nano_units=0, currency="USD",
                     cost_source="configured_price", price_input_nano_units_per_million=0,
                     price_currency="USD", price_effective_at=NOW, price_source="curated")
        connection.commit()
        assert connection.execute(
            "SELECT cost_nano_units, currency FROM ai_usage WHERE id='unknown-cost'"
        ).fetchone() == (None, None)
        assert connection.execute(
            "SELECT cost_nano_units, currency FROM ai_usage WHERE id='zero-cost'"
        ).fetchone() == (0, "USD")

        with pytest.raises(sqlite3.IntegrityError):
            insert_usage(connection, usage_id="duplicate-key", idempotency_key="idem-zero")
        with pytest.raises(sqlite3.IntegrityError):
            insert_usage(connection, usage_id="negative-count", idempotency_key="idem-negative-count", input_tokens=-1,
                         usage_source="provider_reported")
        with pytest.raises(sqlite3.IntegrityError):
            insert_usage(connection, usage_id="negative-price", idempotency_key="idem-negative-price",
                         usage_source="unavailable", cost_source="unavailable",
                         price_input_nano_units_per_million=-1, price_currency="USD",
                         price_effective_at=NOW, price_source="curated")
        with pytest.raises(sqlite3.IntegrityError):
            insert_usage(connection, usage_id="invalid-currency", idempotency_key="idem-invalid-currency",
                         input_tokens=1, usage_source="provider_reported", cost_nano_units=1,
                         currency="usd", cost_source="provider_reported")
        with pytest.raises(sqlite3.IntegrityError):
            insert_usage(connection, usage_id="invented-zero", idempotency_key="idem-invented-zero",
                         input_tokens=None, usage_source="unavailable", cost_nano_units=0,
                         currency="USD", cost_source="unavailable")
        with pytest.raises(sqlite3.IntegrityError):
            insert_usage(connection, usage_id="missing-completion", idempotency_key="idem-missing-completion",
                         outcome="succeeded")
        with pytest.raises(sqlite3.IntegrityError):
            insert_usage(connection, usage_id="wrong-price-currency", idempotency_key="idem-wrong-price-currency",
                         input_tokens=1, usage_source="provider_reported", cost_nano_units=1, currency="EUR",
                         cost_source="configured_price", price_input_nano_units_per_million=1,
                         price_currency="USD", price_effective_at=NOW, price_source="curated")
        with pytest.raises(sqlite3.IntegrityError):
            insert_usage(connection, usage_id="missing-model", idempotency_key="idem-missing-model",
                         model_id="missing")
        with pytest.raises(sqlite3.IntegrityError):
            insert_usage(connection, usage_id="missing-provider", idempotency_key="idem-missing-provider",
                         provider_id="missing")
        with pytest.raises(sqlite3.IntegrityError):
            insert_usage(connection, usage_id="missing-job", idempotency_key="idem-missing-job", job_id="missing")
    finally:
        connection.close()


def test_referenced_rows_are_restricted_and_usage_project_id_is_a_restrictive_foreign_key(migrated_db):
    connection = connect_raw(migrated_db)
    try:
        insert_provider(connection)
        insert_model(connection)
        connection.execute(
            "INSERT INTO jobs (id, type, status, retry_policy, created_at) "
            "VALUES ('job-ref', 'demo.no_retry', 'queued', 'fail', ?)", (NOW,),
        )
        insert_project(connection, "future-project")
        connection.commit()
        insert_usage(connection, usage_id="attempt-ref", idempotency_key="idem-ref", job_id="job-ref",
                     project_id="future-project")
        connection.commit()
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("DELETE FROM jobs WHERE id='job-ref'")
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("DELETE FROM ai_models WHERE id='gemini-fast'")
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("DELETE FROM ai_providers WHERE id='gemini'")
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("DELETE FROM projects WHERE id='future-project'")
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            insert_usage(connection, usage_id="attempt-orphan", idempotency_key="idem-orphan",
                         project_id="no-such-project")
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute("SELECT project_id FROM ai_usage WHERE id='attempt-ref'").fetchone() == (
            "future-project",
        )
    finally:
        connection.close()


def test_0003_downgrade_and_reupgrade_preserve_m1_tables(migrated_db):
    command.downgrade(alembic_config(migrated_db), "0002")
    assert current_revision(migrated_db) == "0002"
    connection = sqlite3.connect(migrated_db)
    names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    connection.close()
    assert not {"ai_providers", "ai_models", "ai_defaults", "ai_usage"} & names
    assert {"settings", "jobs", "job_steps", "job_logs"} <= names
    command.upgrade(alembic_config(migrated_db), "head")
    assert current_revision(migrated_db) == head_revision()
