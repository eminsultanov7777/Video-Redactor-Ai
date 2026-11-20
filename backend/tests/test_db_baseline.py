from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, inspect, select

from app.db.engine import (
    REQUIRED_PRAGMAS,
    Database,
    DatabaseConfigurationError,
    connect_raw,
    read_pragmas,
    validate_database_path,
)
from app.db.models import Setting, metadata, utc_now
from app.db.schema import (
    DatabaseNotEmptyError,
    SchemaMismatchError,
    current_revision,
    ensure_database,
    head_revision,
    initialize_database,
    require_schema_at_head,
)


@pytest.fixture
def db_path(layout):
    path = layout.database_path
    ensure_database(path)
    return path


def test_ensure_database_creates_a_new_database_at_head(layout):
    assert not layout.database_path.exists()
    assert ensure_database(layout.database_path) == head_revision()
    assert current_revision(layout.database_path) == head_revision() == "0002"


def test_every_connection_reads_back_the_required_pragmas(db_path):
    connection = connect_raw(db_path)
    try:
        values = read_pragmas(connection.cursor())
    finally:
        connection.close()
    expected = {name: value for name, _sql, value in REQUIRED_PRAGMAS}
    assert {**values, "journal_mode": str(values["journal_mode"]).lower()} == expected


def test_migration_matches_the_model_metadata(db_path):
    engine = create_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        inspector = inspect(engine)
        migrated = set(inspector.get_table_names()) - {"alembic_version"}
        assert migrated == set(metadata.tables)
        for table in metadata.tables.values():
            columns = {column["name"] for column in inspector.get_columns(table.name)}
            assert columns == {column.name for column in table.columns}
            checks = {check["name"] for check in inspector.get_check_constraints(table.name)}
            assert checks == {c.name for c in table.constraints if c.__class__.__name__ == "CheckConstraint"}
    finally:
        engine.dispose()


def test_startup_refuses_a_database_not_at_head(db_path):
    connection = sqlite3.connect(db_path)
    connection.execute("UPDATE alembic_version SET version_num = '0000'")
    connection.commit()
    connection.close()
    with pytest.raises(SchemaMismatchError, match="not the head"):
        ensure_database(db_path)


def test_startup_refuses_a_foreign_sqlite_file(layout):
    connection = sqlite3.connect(layout.database_path)
    connection.execute("CREATE TABLE something_else (x)")
    connection.commit()
    connection.close()
    with pytest.raises(SchemaMismatchError):
        require_schema_at_head(layout.database_path)
    with pytest.raises(DatabaseNotEmptyError):
        initialize_database(layout.database_path)


@pytest.mark.parametrize("value", [":memory:", "file:x.db", "relative.db", r"\\server\share\x.db"])
def test_database_path_must_be_a_local_absolute_file(value):
    from pathlib import Path

    with pytest.raises(DatabaseConfigurationError):
        validate_database_path(Path(value))


def test_write_and_read_sessions_round_trip_utc_timestamps(db_path):
    database = Database(db_path)
    moment = datetime(2026, 11, 20, 12, 0, tzinfo=timezone(timedelta(hours=4)))
    try:
        with database.write() as session:
            session.add(Setting(key="ui.theme", value_json='"dark"', updated_at=moment))
        with database.read() as session:
            row = session.scalars(select(Setting)).one()
        assert row.updated_at == moment.astimezone(timezone.utc)
        with pytest.raises(Exception), database.write() as session:
            session.add(Setting(key="bad", value_json="not json", updated_at=utc_now()))
        with database.read() as session:
            assert session.scalars(select(Setting.key)).all() == ["ui.theme"]
    finally:
        database.dispose()


def test_naive_timestamps_are_refused(db_path):
    database = Database(db_path)
    try:
        with pytest.raises(Exception, match="naive"), database.write() as session:
            session.add(Setting(key="k", value_json="1", updated_at=datetime(2026, 1, 1)))
            session.flush()
    finally:
        database.dispose()


def test_upgrade_from_0001_backs_up_first_and_keeps_data(layout, monkeypatch, settings):
    from alembic import command

    from app import cli
    from app.db.schema import alembic_config

    layout.database_path.parent.mkdir(parents=True, exist_ok=True)
    command.upgrade(alembic_config(layout.database_path), "0001")
    connection = sqlite3.connect(layout.database_path)
    connection.execute("INSERT INTO settings VALUES ('kept', '1', '2026-11-20T00:00:00.000000Z')")
    connection.commit()
    connection.close()
    with pytest.raises(SchemaMismatchError):
        ensure_database(layout.database_path)

    assert cli.main(["db", "upgrade"]) == 0
    assert current_revision(layout.database_path) == head_revision()
    backups = sorted(layout.folder("backups").glob("*.sqlite"))
    assert len(backups) == 1
    old = sqlite3.connect(backups[0])
    assert old.execute("SELECT version_num FROM alembic_version").fetchone() == ("0001",)
    old.close()
    connection = sqlite3.connect(layout.database_path)
    assert connection.execute("SELECT value_json FROM settings WHERE key = 'kept'").fetchone() == ("1",)
    connection.close()
    assert cli.main(["db", "upgrade"]) == 0  # already at head: no second backup
    assert len(list(layout.folder("backups").glob("*.sqlite"))) == 1


def test_every_migration_downgrades_cleanly(db_path):
    from alembic import command

    from app.db.schema import alembic_config

    command.downgrade(alembic_config(db_path), "base")
    assert current_revision(db_path) is None
    command.upgrade(alembic_config(db_path), "head")
    assert current_revision(db_path) == head_revision()
