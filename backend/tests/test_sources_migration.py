"""Migration 0007: research sources and immutable snapshots (M3.0-B)."""

from __future__ import annotations

import hashlib
import sqlite3
import uuid
from pathlib import Path

import pytest
from alembic import command

from app import cli
from app.db.backup import verify_backup
from app.db.engine import connect_raw
from app.db.schema import alembic_config, current_revision, ensure_database, head_revision
from tests.test_db_baseline import check_constraint_names, model_check_constraint_names, schema_differences

NOW = "2026-11-22T00:00:00.000000Z"
TRIGGERS = {"trg_source_snapshots_no_update", "trg_source_snapshots_no_delete", "trg_sources_no_delete",
            "trg_sources_provenance_immutable"}


def _rows(path: Path, table: str) -> list[tuple]:
    connection = sqlite3.connect(path)
    try:
        return connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
    finally:
        connection.close()


def _names(path: Path, kind: str) -> set[str]:
    connection = sqlite3.connect(path)
    try:
        return {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = ?", (kind,))}
    finally:
        connection.close()


def _insert_source(connection: sqlite3.Connection, project_id: str, *, public_id: str | None = None) -> int:
    cursor = connection.execute(
        "INSERT INTO sources (public_id, project_id, title, source_category, status, version, created_at, updated_at) "
        "VALUES (?, ?, 'Title', 'official', 'active', 1, ?, ?)", (public_id or str(uuid.uuid4()), project_id, NOW, NOW))
    return cursor.lastrowid


def _insert_snapshot(connection: sqlite3.Connection, source_id: int, version: int = 1, data: bytes = b"text") -> None:
    connection.execute(
        "INSERT INTO source_snapshots (public_id, source_id, version, captured_at, capture_method, content_type, "
        "content, size_bytes, sha256) VALUES (?, ?, ?, ?, 'manual', 'text/plain', ?, ?, ?)",
        (str(uuid.uuid4()), source_id, version, NOW, data, len(data), hashlib.sha256(data).hexdigest()))


def _project(connection: sqlite3.Connection, internal_id: str = "p1") -> str:
    public_id = str(uuid.uuid5(uuid.UUID("d8facc00-dda0-4c7a-80fe-16d80ee2051d"), internal_id))
    connection.execute("INSERT INTO projects (id, public_id, name, status, origin, version, created_at, updated_at) "
                       "VALUES (?, ?, 'Project', 'active', 'user', 1, ?, ?)", (internal_id, public_id, NOW, NOW))
    return internal_id


def test_fresh_database_has_the_tables_triggers_and_restrictive_foreign_keys(layout):
    ensure_database(layout.database_path)
    path = layout.database_path
    assert current_revision(path) == head_revision() == "0007"
    assert {"sources", "source_snapshots"} <= _names(path, "table")
    assert TRIGGERS <= _names(path, "trigger")
    assert schema_differences(path) == [] and check_constraint_names(path) == model_check_constraint_names()
    connection = connect_raw(path)
    try:
        fks = {table: [(row[2], row[3], row[6]) for row in connection.execute(f"PRAGMA foreign_key_list('{table}')")]
               for table in ("sources", "source_snapshots")}
        assert fks == {"sources": [("projects", "project_id", "RESTRICT")],
                       "source_snapshots": [("sources", "source_id", "RESTRICT")]}
    finally:
        connection.close()


def test_upgrade_from_0006_keeps_projects_jobs_and_usage_unchanged(layout, settings):
    path = layout.database_path
    path.parent.mkdir(parents=True, exist_ok=True)
    command.upgrade(alembic_config(path), "0006")
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA foreign_keys = ON")
    project = _project(connection, "legacy/ä")
    connection.execute("INSERT INTO jobs (id, type, status, retry_policy, created_at, project_id) "
                       "VALUES ('job-1', 'system.backup', 'succeeded', 'resume', ?, ?)", (NOW, project))
    connection.commit()
    connection.close()
    before = {table: _rows(path, table) for table in ("projects", "jobs", "job_steps", "job_logs", "ai_usage")}

    assert cli.main(["db", "upgrade"]) == 0
    assert current_revision(path) == "0007"
    assert {table: _rows(path, table) for table in before} == before
    (backup,) = layout.folder("backups").glob("*.sqlite")
    assert verify_backup(backup).revision == "0006"
    assert schema_differences(path) == []


def test_foreign_keys_and_constraints_hold(layout):
    ensure_database(layout.database_path)
    connection = connect_raw(layout.database_path)
    try:
        project = _project(connection)
        source = _insert_source(connection, project)
        _insert_snapshot(connection, source)
        connection.commit()
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            _insert_source(connection, "no-such-project")
        connection.rollback()
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            _insert_snapshot(connection, 9999)
        connection.rollback()
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            _insert_snapshot(connection, source, version=1, data=b"other")
        connection.rollback()
        with pytest.raises(sqlite3.IntegrityError, match="content_size"):
            connection.execute(
                "INSERT INTO source_snapshots (public_id, source_id, version, captured_at, capture_method, "
                "content_type, content, size_bytes, sha256) VALUES (?, ?, 2, ?, 'manual', 'text/plain', ?, 99, ?)",
                (str(uuid.uuid4()), source, NOW, b"abc", "a" * 64))
        connection.rollback()
        with pytest.raises(sqlite3.IntegrityError, match="content_size"):  # text, not BLOB, is refused
            connection.execute(
                "INSERT INTO source_snapshots (public_id, source_id, version, captured_at, capture_method, "
                "content_type, content, size_bytes, sha256) VALUES (?, ?, 2, ?, 'manual', 'text/plain', 'abc', 3, ?)",
                (str(uuid.uuid4()), source, NOW, "a" * 64))
        connection.rollback()
        with pytest.raises(sqlite3.IntegrityError, match="sha256_format"):
            _insert_snapshot_raw = ("INSERT INTO source_snapshots (public_id, source_id, version, captured_at, "
                                    "capture_method, content_type, content, size_bytes, sha256) "
                                    "VALUES (?, ?, 2, ?, 'manual', 'text/plain', ?, 3, 'NOTAHASH')")
            connection.execute(_insert_snapshot_raw, (str(uuid.uuid4()), source, NOW, b"abc"))
        connection.rollback()
        with pytest.raises(sqlite3.IntegrityError, match="url_scheme"):
            connection.execute("INSERT INTO sources (public_id, project_id, title, url, source_category, status, "
                               "version, created_at, updated_at) VALUES (?, ?, 't', 'javascript:x', 'official', "
                               "'active', 1, ?, ?)", (str(uuid.uuid4()), project, NOW, NOW))
        connection.rollback()
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            connection.execute("DELETE FROM projects WHERE id = ?", (project,))
        connection.rollback()
    finally:
        connection.close()


def test_downgrade_refuses_while_sources_exist_and_is_clean_without_them(layout):
    path = layout.database_path
    ensure_database(path)
    command.downgrade(alembic_config(path), "0006")  # no sources: clean
    assert current_revision(path) == "0006"
    assert not ({"sources", "source_snapshots"} & _names(path, "table")) and not (TRIGGERS & _names(path, "trigger"))
    command.upgrade(alembic_config(path), "head")
    connection = connect_raw(path)
    project = _project(connection)
    _insert_snapshot(connection, _insert_source(connection, project))
    connection.commit()
    connection.close()
    with pytest.raises(RuntimeError, match="cannot downgrade below 0007"):
        command.downgrade(alembic_config(path), "0006")
    assert current_revision(path) == "0007"
    assert len(_rows(path, "source_snapshots")) == 1
