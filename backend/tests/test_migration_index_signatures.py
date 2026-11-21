"""Index-definition safety in migrations 0005 and 0006 (M3.0-A final audit fixes).

* 0005 supports only plain, full indexes on ``jobs``/``ai_usage``. Partial and expression indexes, and
  unreadable index metadata, are refused by a read-only preflight before any change; no SQL predicate or
  expression text is ever compared. Supported indexes are compared by name, UNIQUE, key columns, sort
  order and collation across the rebuild.
* 0006 accepts the ``projects`` primary key only as ``id`` ascending with BINARY collation.
"""

from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

import pytest
from alembic import command

from app.db.schema import alembic_config, current_revision
from tests.test_ai_schema import NOW, insert_usage, seed_registry

VERSIONS = Path(__file__).resolve().parents[1] / "app" / "db" / "migrations" / "versions"


def _load(filename: str):
    spec = importlib.util.spec_from_file_location(f"audit_{filename[:-3]}", VERSIONS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


M0005 = _load("0005_projects.py")


def _index_metadata(ddl: str, name: str = "custom_ix") -> tuple[str, int, int, list[tuple]]:
    """(name, unique, partial, index_xinfo rows) of one index created in a throwaway in-memory table."""
    connection = sqlite3.connect(":memory:")
    try:
        connection.execute("CREATE TABLE jobs (id TEXT PRIMARY KEY, type TEXT, status TEXT, note TEXT)")
        connection.execute(ddl)
        unique, partial = next((row[2], row[4]) for row in connection.execute("PRAGMA index_list('jobs')")
                               if row[1] == name)
        xinfo = [tuple(row) for row in connection.execute(f"PRAGMA index_xinfo('{name}')")]
        return name, unique, partial, xinfo
    finally:
        connection.close()


def _signature(ddl: str, name: str = "custom_ix") -> tuple:
    return M0005._index_signature(*_index_metadata(ddl, name))


def _master(path: Path) -> list[tuple]:
    connection = sqlite3.connect(path)
    try:
        return connection.execute("SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name").fetchall()
    finally:
        connection.close()


def _rows(path: Path, table: str) -> list[tuple]:
    connection = sqlite3.connect(path)
    try:
        return connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
    finally:
        connection.close()


# --------------------------------------------------------------------------- 0005 comparator

def test_the_source_has_no_control_characters():
    for filename in ("0005_projects.py", "0006_project_public_ids.py"):
        text = (VERSIONS / filename).read_text(encoding="utf-8")
        assert not [ch for ch in text if ord(ch) < 32 and ch not in "\n\r\t"], filename


def test_no_sql_text_normalisation_or_predicate_parsing_remains_in_0005():
    for name in ("_normalise_sql", "_where_clause", "_split_index_sql"):
        assert not hasattr(M0005, name), name
    source = (VERSIONS / "0005_projects.py").read_text(encoding="utf-8")
    assert "SELECT sql FROM sqlite_master WHERE type='index'" not in source  # index SQL is never compared


def test_the_signature_records_name_uniqueness_columns_order_and_collation_only():
    assert _signature("CREATE UNIQUE INDEX custom_ix ON jobs(type, status)") == (
        "custom_ix", 1, (("type", 0, "BINARY"), ("status", 0, "BINARY")))


def test_collation_sort_order_uniqueness_and_columns_are_part_of_the_signature():
    base = _signature("CREATE UNIQUE INDEX custom_ix ON jobs(type)")
    assert base != _signature("CREATE UNIQUE INDEX custom_ix ON jobs(type COLLATE NOCASE)")
    assert base != _signature("CREATE UNIQUE INDEX custom_ix ON jobs(type DESC)")
    assert base != _signature("CREATE INDEX custom_ix ON jobs(type)")
    assert base != _signature("CREATE UNIQUE INDEX custom_ix ON jobs(status)")


@pytest.mark.parametrize("ddl", [
    "CREATE UNIQUE INDEX custom_ix ON jobs(type) WHERE status - -1 > 0",
    "CREATE UNIQUE INDEX custom_ix ON jobs(type) WHERE status--1 > 0",
    "CREATE INDEX custom_ix ON jobs(type) WHERE status = 'running'",
], ids=["minus-minus", "comment", "plain-predicate"])
def test_a_partial_index_can_never_produce_a_signature(ddl):
    with pytest.raises(M0005.LegacyAttributionError, match="partial index"):
        _signature(ddl)


@pytest.mark.parametrize("ddl", [
    "CREATE INDEX custom_ix ON jobs(lower(type))",
    "CREATE INDEX custom_ix ON jobs(upper(type))",
    "CREATE UNIQUE INDEX custom_ix ON jobs(type || 'x')",
], ids=["lower", "upper", "concat"])
def test_an_expression_index_can_never_produce_a_signature(ddl):
    # Expressions are rejected outright, so two different expressions can never compare as equivalent.
    with pytest.raises(M0005.LegacyAttributionError, match="expression"):
        _signature(ddl)


# --------------------------------------------------------------------------- 0005 migrations

def _at_0004(path: Path, *ddl: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    command.upgrade(alembic_config(path), "0004")
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA foreign_keys = ON")
    seed_registry(connection)
    connection.execute("INSERT INTO jobs (id, type, status, retry_policy, created_at, project_id) "
                       "VALUES ('job-1', 'demo.no_retry', 'failed', 'fail', ?, 'legacy')", (NOW,))
    insert_usage(connection, usage_id="u1", idempotency_key="u1", project_id="legacy", job_id="job-1",
                 purpose="script_draft")
    for statement in ddl:
        connection.execute(statement)
    connection.commit()
    connection.close()


@pytest.fixture
def no_rebuild(monkeypatch):
    """Arm to fail the test if a batch rebuild (or any batch operation) is started."""
    import alembic.op

    started: list[str] = []

    def refuse(table, *_args, **_kwargs):
        started.append(table)
        raise AssertionError(f"a batch rebuild of {table} was started; the preflight must refuse first")

    def arm() -> list[str]:  # called after the 0004 setup, which itself uses batch mode
        monkeypatch.setattr(alembic.op, "batch_alter_table", refuse)
        return started

    return arm


@pytest.mark.parametrize(("table", "name", "ddl"), [
    ("jobs", "custom_math", "CREATE UNIQUE INDEX custom_math ON jobs(type) WHERE status - -1 > 0"),
    ("jobs", "custom_comment", "CREATE UNIQUE INDEX custom_comment ON jobs(type) WHERE status--1 > 0"),
    ("ai_usage", "custom_usage_partial",
     "CREATE UNIQUE INDEX custom_usage_partial ON ai_usage(purpose) WHERE outcome = 'started'"),
], ids=["jobs-minus-minus", "jobs-comment", "ai_usage-partial"])
def test_0005_refuses_partial_indexes_before_any_change(layout, no_rebuild, table, name, ddl):
    path = layout.database_path
    _at_0004(path, ddl)
    started = no_rebuild()
    master, jobs, usage = _master(path), _rows(path, "jobs"), _rows(path, "ai_usage")
    index_sql = next(row[3] for row in master if row[1] == name)

    with pytest.raises(RuntimeError, match=rf"partial index '{name}' is attached to {table}.*unsupported by "
                                           r"migration 0005.*No change was made"):
        command.upgrade(alembic_config(path), "head")

    assert started == []  # the preflight refused before any batch operation
    assert current_revision(path) == "0004"
    after = _master(path)
    assert after == master
    assert not [row for row in after if row[1] == "projects"]
    assert next(row[3] for row in after if row[1] == name) == index_sql  # byte-identical
    assert _rows(path, "jobs") == jobs and _rows(path, "ai_usage") == usage


@pytest.mark.parametrize("ddl", [
    "CREATE INDEX custom_expr ON jobs(lower(type))",
    "CREATE UNIQUE INDEX custom_expr ON jobs(lower(id))",
    "CREATE INDEX custom_expr ON ai_usage(purpose || 'x')",
], ids=["jobs", "jobs-unique", "ai_usage"])
def test_0005_refuses_expression_indexes_before_any_change(layout, no_rebuild, ddl):
    path = layout.database_path
    _at_0004(path, ddl)
    started = no_rebuild()
    master, jobs = _master(path), _rows(path, "jobs")

    with pytest.raises(RuntimeError, match="expression index 'custom_expr'.*No change was made"):
        command.upgrade(alembic_config(path), "head")

    assert started == []
    assert current_revision(path) == "0004"
    assert _master(path) == master and _rows(path, "jobs") == jobs


def test_0005_fails_closed_when_index_metadata_cannot_be_read(layout, monkeypatch):
    from sqlalchemy.engine import Connection

    path = layout.database_path
    _at_0004(path)
    master = _master(path)
    real = Connection.exec_driver_sql

    def broken_xinfo(self, statement, *args, **kwargs):
        if "index_xinfo" in statement:
            raise sqlite3.OperationalError("simulated metadata failure")
        return real(self, statement, *args, **kwargs)

    monkeypatch.setattr(Connection, "exec_driver_sql", broken_xinfo)
    with pytest.raises(RuntimeError, match="could not inspect indexes on jobs or ai_usage"):
        command.upgrade(alembic_config(path), "head")
    monkeypatch.undo()
    assert current_revision(path) == "0004" and _master(path) == master


# --------------------------------------------------------------------------- 0006 primary key

def _at_0005_with_primary_key(path: Path, column_sql: str | None = None, pk_sql: str | None = None) -> None:
    """A disposable database at 0005 whose ``projects`` table is rebuilt with a modified primary key."""
    path.parent.mkdir(parents=True, exist_ok=True)
    command.upgrade(alembic_config(path), "0004")
    connection = sqlite3.connect(path)
    connection.execute("INSERT INTO jobs (id, type, status, retry_policy, created_at, project_id) "
                       "VALUES ('job-1', 'demo.no_retry', 'failed', 'fail', ?, 'Legacy')", (NOW,))
    connection.commit()
    connection.close()
    command.upgrade(alembic_config(path), "0005")
    if column_sql is None and pk_sql is None:
        return
    connection = sqlite3.connect(path, isolation_level=None)
    try:
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute("PRAGMA legacy_alter_table = ON")  # keep the children's REFERENCES projects
        ddl = connection.execute("SELECT sql FROM sqlite_master WHERE name='projects'").fetchone()[0]
        if column_sql is not None:
            assert "id VARCHAR(40) NOT NULL" in ddl
            ddl = ddl.replace("id VARCHAR(40) NOT NULL", column_sql, 1)
        if pk_sql is not None:
            assert "CONSTRAINT pk_projects PRIMARY KEY (id)" in ddl
            ddl = ddl.replace("CONSTRAINT pk_projects PRIMARY KEY (id)", pk_sql, 1)
        connection.execute("BEGIN")
        connection.execute("ALTER TABLE projects RENAME TO projects_old")
        connection.execute(ddl)
        connection.execute("INSERT INTO projects SELECT * FROM projects_old")
        connection.execute("DROP TABLE projects_old")
        connection.execute("CREATE INDEX ix_projects_status_created_at ON projects (status, created_at)")
        connection.execute("COMMIT")
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert {row[2] for row in connection.execute("PRAGMA foreign_key_list('jobs')")} >= {"projects"}
    finally:
        connection.close()


def _pk_key(path: Path) -> list[tuple]:
    connection = sqlite3.connect(path)
    try:
        (name,) = [row[1] for row in connection.execute("PRAGMA index_list('projects')") if row[3] == "pk"]
        return [(row[2], row[3], row[4]) for row in connection.execute(f"PRAGMA index_xinfo('{name}')")
                if row[5] == 1]
    finally:
        connection.close()


def test_0006_refuses_a_nocase_primary_key_instead_of_changing_uniqueness(layout):
    path = layout.database_path
    _at_0005_with_primary_key(path, column_sql="id VARCHAR(40) COLLATE NOCASE NOT NULL")
    assert _pk_key(path) == [("id", 0, "NOCASE")]
    master, projects = _master(path), _rows(path, "projects")

    with pytest.raises(RuntimeError, match="index 'sqlite_autoindex_projects_1'.*No change was made"):
        command.upgrade(alembic_config(path), "head")

    assert current_revision(path) == "0005"
    assert _master(path) == master and _rows(path, "projects") == projects
    connection = sqlite3.connect(path)
    try:  # case-insensitive uniqueness is still exactly as it was
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            connection.execute("INSERT INTO projects (id, name, status, origin, version, created_at, updated_at) "
                               "VALUES ('LEGACY', 'x', 'active', 'user', 1, ?, ?)", (NOW, NOW))
    finally:
        connection.close()


def test_0006_refuses_a_descending_primary_key(layout):
    path = layout.database_path
    _at_0005_with_primary_key(path, pk_sql="CONSTRAINT pk_projects PRIMARY KEY (id DESC)")
    assert _pk_key(path) == [("id", 1, "BINARY")]
    master, projects = _master(path), _rows(path, "projects")

    with pytest.raises(RuntimeError, match="index 'sqlite_autoindex_projects_1'.*No change was made"):
        command.upgrade(alembic_config(path), "head")

    assert current_revision(path) == "0005"
    assert _master(path) == master and _rows(path, "projects") == projects


def test_0006_upgrades_the_ordinary_primary_key(layout):
    path = layout.database_path
    _at_0005_with_primary_key(path)
    assert _pk_key(path) == [("id", 0, "BINARY")]
    command.upgrade(alembic_config(path), "0006")
    assert current_revision(path) == "0006"
    assert _pk_key(path) == [("id", 0, "BINARY")]


def test_0006_fails_closed_when_index_metadata_cannot_be_read(layout, monkeypatch):
    from sqlalchemy.engine import Connection

    path = layout.database_path
    _at_0005_with_primary_key(path)
    master = _master(path)
    real = Connection.exec_driver_sql

    def broken_xinfo(self, statement, *args, **kwargs):
        if "index_xinfo" in statement:
            raise sqlite3.OperationalError("simulated metadata failure")
        return real(self, statement, *args, **kwargs)

    monkeypatch.setattr(Connection, "exec_driver_sql", broken_xinfo)
    with pytest.raises(RuntimeError, match="could not inspect indexes on projects"):
        command.upgrade(alembic_config(path), "head")
    monkeypatch.undo()
    assert current_revision(path) == "0005" and _master(path) == master
