"""Index-definition safety in migrations 0005 and 0006 (M3.0-A final audit fixes).

* 0005 compares a full signature of every index on ``jobs``/``ai_usage`` across its rebuild; the comparator
  itself is tested here (partial predicates, expressions), not only migrations that happen to succeed.
* 0005 refuses expression indexes in a read-only preflight.
* 0006 accepts the ``projects`` primary key only as ``id`` ascending with BINARY collation.
"""

from __future__ import annotations

import importlib.util
import sqlite3
from contextlib import contextmanager
from pathlib import Path

import pytest
from alembic import command

from app.db.schema import alembic_config, current_revision
from tests.test_ai_schema import NOW

VERSIONS = Path(__file__).resolve().parents[1] / "app" / "db" / "migrations" / "versions"


def _load(filename: str):
    spec = importlib.util.spec_from_file_location(f"audit_{filename[:-3]}", VERSIONS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


M0005 = _load("0005_projects.py")


def _signature(ddl: str, name: str = "custom_ix") -> tuple:
    """Signature of one index created in a throwaway in-memory table."""
    connection = sqlite3.connect(":memory:")
    try:
        connection.execute("CREATE TABLE jobs (id TEXT PRIMARY KEY, type TEXT, status TEXT, note TEXT)")
        connection.execute(ddl)
        unique, partial = next((row[2], row[4]) for row in connection.execute("PRAGMA index_list('jobs')")
                               if row[1] == name)
        xinfo = [tuple(row) for row in connection.execute(f"PRAGMA index_xinfo('{name}')")]
        sql = connection.execute("SELECT sql FROM sqlite_master WHERE name=?", (name,)).fetchone()[0]
        return M0005._index_signature(name, unique, partial, sql, xinfo)
    finally:
        connection.close()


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


@pytest.mark.parametrize(("sql", "expected"), [
    ("CREATE UNIQUE INDEX i ON jobs(type) WHERE status='running'", "status='running'"),
    ("CREATE UNIQUE INDEX i ON jobs (type) WHERE status = 'running'", "status='running'"),
    ("create index i on jobs(type)\n  where   status  IS NOT NULL", "status IS NOT NULL"),
    ("CREATE INDEX i ON jobs(type) WHERE(status='a')", "(status='a')"),
    ("CREATE INDEX i ON jobs(type) WHERE note = 'two  spaces WHERE x'", "note='two  spaces WHERE x'"),
    ("CREATE INDEX \"where(\" ON jobs(\"a)b\") WHERE status = 'x'", "status='x'"),
    ("CREATE INDEX i ON jobs(type)", None),
    (None, None),
])
def test_where_clause_extracts_and_normalises_partial_predicates(sql, expected):
    assert M0005._where_clause(sql) == expected


@pytest.mark.parametrize("sql", [
    "CREATE INDEX i ON jobs(type) WHEREstatus='x'",
    "CREATE INDEX i ON jobs(type) WHERE   ",
    "CREATE INDEX i ON jobs(type",
])
def test_where_clause_fails_closed_on_unparseable_definitions(sql):
    with pytest.raises(M0005.LegacyAttributionError):
        M0005._where_clause(sql)


def test_different_partial_predicates_have_different_signatures():
    running = _signature("CREATE UNIQUE INDEX custom_ix ON jobs(type) WHERE status='running'")
    failed = _signature("CREATE UNIQUE INDEX custom_ix ON jobs(type) WHERE status='failed'")
    assert running[3] == "status='running'" and failed[3] == "status='failed'"
    assert running != failed
    # Whitespace-only differences outside literals are not differences.
    assert running == _signature("CREATE UNIQUE INDEX custom_ix ON jobs (type)  WHERE status = 'running'")


def test_collation_sort_order_and_uniqueness_are_part_of_the_signature():
    base = _signature("CREATE UNIQUE INDEX custom_ix ON jobs(type)")
    assert base != _signature("CREATE UNIQUE INDEX custom_ix ON jobs(type COLLATE NOCASE)")
    assert base != _signature("CREATE UNIQUE INDEX custom_ix ON jobs(type DESC)")
    assert base != _signature("CREATE INDEX custom_ix ON jobs(type)")


def test_different_expression_definitions_never_compare_equal():
    lower = _signature("CREATE INDEX custom_ix ON jobs(lower(type))")
    upper = _signature("CREATE INDEX custom_ix ON jobs(upper(type))")
    concatenated = _signature("CREATE INDEX custom_ix ON jobs(type || 'x')")
    assert lower[4] == "lower(type)" and upper[4] == "upper(type)"
    assert len({lower, upper, concatenated}) == 3  # not collapsed to a shared placeholder
    assert lower == _signature("CREATE INDEX custom_ix ON jobs( lower( type ) )")


# --------------------------------------------------------------------------- 0005 migrations

def _at_0004_with_jobs(path: Path, *ddl: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    command.upgrade(alembic_config(path), "0004")
    connection = sqlite3.connect(path)
    connection.execute("INSERT INTO jobs (id, type, status, retry_policy, created_at, project_id) "
                       "VALUES ('job-1', 'demo.no_retry', 'failed', 'fail', ?, 'legacy')", (NOW,))
    for statement in ddl:
        connection.execute(statement)
    connection.commit()
    connection.close()


def test_a_predicate_changed_by_the_rebuild_is_rolled_back(layout, monkeypatch):
    import alembic.op

    path = layout.database_path
    _at_0004_with_jobs(path, "CREATE UNIQUE INDEX custom_partial ON jobs(type) WHERE status='running'")
    master, jobs = _master(path), _rows(path, "jobs")
    real_batch = alembic.op.batch_alter_table

    @contextmanager
    def predicate_changing_batch(table, **kwargs):  # simulate a rebuild that alters the predicate
        with real_batch(table, **kwargs) as batch:
            yield batch
        if table == "jobs":
            bind = alembic.op.get_bind()
            bind.exec_driver_sql("DROP INDEX custom_partial")
            bind.exec_driver_sql("CREATE UNIQUE INDEX custom_partial ON jobs(type) WHERE status='failed'")

    monkeypatch.setattr(alembic.op, "batch_alter_table", predicate_changing_batch)
    with pytest.raises(RuntimeError, match=r"jobs: index definition\(s\) \['custom_partial'\]"):
        command.upgrade(alembic_config(path), "head")

    assert current_revision(path) == "0004"
    assert _master(path) == master  # original predicate status='running' kept
    assert _rows(path, "jobs") == jobs


@pytest.mark.parametrize("ddl", [
    "CREATE INDEX custom_expr ON jobs(lower(type))",
    "CREATE UNIQUE INDEX custom_expr ON jobs(lower(id))",
    "CREATE INDEX custom_expr ON ai_usage(purpose || 'x')",
], ids=["jobs", "jobs-unique", "ai_usage"])
def test_0005_refuses_expression_indexes_before_any_change(layout, monkeypatch, ddl):
    import alembic.op

    path = layout.database_path
    _at_0004_with_jobs(path, ddl)
    master, jobs = _master(path), _rows(path, "jobs")

    def no_rebuild(*_args, **_kwargs):
        raise AssertionError("the preflight must refuse before any table rebuild")

    monkeypatch.setattr(alembic.op, "batch_alter_table", no_rebuild)
    with pytest.raises(RuntimeError, match="expression index 'custom_expr'.*No change was made"):
        command.upgrade(alembic_config(path), "head")

    assert current_revision(path) == "0004"
    assert _master(path) == master and _rows(path, "jobs") == jobs


def test_0005_fails_closed_when_index_metadata_cannot_be_read(layout, monkeypatch):
    from sqlalchemy.engine import Connection

    path = layout.database_path
    _at_0004_with_jobs(path)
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
    command.upgrade(alembic_config(path), "head")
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
