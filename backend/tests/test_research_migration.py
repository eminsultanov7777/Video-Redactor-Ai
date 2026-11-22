"""Migration 0007: research foundation tables (M3.0-B)."""

from __future__ import annotations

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
M0007_TRIGGERS = tuple(
    f"trg_{table}_no_{event}" for table in ("source_snapshots", "research_package_versions", "claims", "claim_evidence",
                                           "content_plan_versions", "approvals", "research_packages", "content_plans")
    for event in ("update", "delete")) + ("trg_sources_no_delete", "trg_sources_provenance_immutable")
TABLES = {"sources", "source_snapshots", "research_packages", "research_package_versions", "claims", "claim_evidence",
          "content_plans", "content_plan_versions", "approvals"}


def _names(path: Path, kind: str) -> set[str]:
    connection = sqlite3.connect(path)
    try:
        return {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = ?", (kind,))}
    finally:
        connection.close()


def _rows(path: Path, table: str) -> list[tuple]:
    connection = sqlite3.connect(path)
    try:
        return connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
    finally:
        connection.close()


def _project(connection, internal_id: str = "p1") -> str:
    public_id = str(uuid.uuid5(uuid.UUID("d8facc00-dda0-4c7a-80fe-16d80ee2051d"), internal_id))
    connection.execute("INSERT INTO projects (id, public_id, name, status, origin, version, created_at, updated_at) "
                       "VALUES (?, ?, 'P', 'active', 'user', 1, ?, ?)", (internal_id, public_id, NOW, NOW))
    return internal_id


def test_fresh_database_has_tables_triggers_and_restrictive_foreign_keys(layout):
    ensure_database(layout.database_path)
    path = layout.database_path
    assert current_revision(path) == head_revision()
    assert TABLES <= _names(path, "table")
    triggers = _names(path, "trigger")
    assert len({name for name in triggers if name.startswith("trg_")}) >= 18
    assert set(M0007_TRIGGERS) <= triggers  # every 0007 trigger survives later migrations (0008 rebuilds)
    assert schema_differences(path) == [] and check_constraint_names(path) == model_check_constraint_names()
    connection = connect_raw(path)
    try:
        for table in TABLES:
            actions = {row[6] for row in connection.execute(f"PRAGMA foreign_key_list('{table}')")}
            assert actions == {"RESTRICT"}, table
    finally:
        connection.close()


def test_upgrade_from_0006_keeps_existing_data(layout, settings):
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
    assert current_revision(path) == head_revision()
    after = {table: _rows(path, table) for table in before}
    # 0008 appends cloud_opt_in_version, cloud_opt_in_at and confidential (= 1) to every existing project.
    width = len(before["projects"][0])
    assert [row[width:] for row in after["projects"]] == [(None, None, 1)]
    after["projects"] = [row[:width] for row in after["projects"]]
    assert after == before
    (backup,) = layout.folder("backups").glob("*.sqlite")
    assert verify_backup(backup).revision == "0006"


def test_snapshot_rows_require_safe_backend_paths_and_matching_types(layout):
    ensure_database(layout.database_path)
    connection = connect_raw(layout.database_path)
    try:
        project = _project(connection)
        source = connection.execute(
            "INSERT INTO sources (public_id, project_id, kind, title, source_category, rights_status, origin_policy, "
            "status, version, created_at, updated_at) VALUES (?, ?, 'text', 't', 'official', 'unknown', 'manual', "
            "'active', 1, ?, ?)", (str(uuid.uuid4()), project, NOW, NOW)).lastrowid
        insert = ("INSERT INTO source_snapshots (public_id, source_id, version, captured_at, capture_method, "
                  "content_type, artifact_path, size_bytes, sha256) VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?)")
        for method, content_type, artifact, size in [
            ("manual_text", "text/plain", "../outside.txt", 3),
            ("manual_text", "text/plain", "projects/../x.txt", 3),
            ("manual_text", "text/plain", "C:/abs.txt", 3),
            ("manual_text", "text/plain", "projects\\x.txt", 3),
            ("manual_file", "text/plain", "projects/a.txt", 3),
            ("manual_text", "application/pdf", "projects/a.pdf", 3),
            ("manual_text", "text/plain", "projects/big.txt", 1_000_001),
        ]:
            with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
                connection.execute(insert, (str(uuid.uuid4()), source, NOW, method, content_type, artifact, size, "a" * 64))
            connection.rollback()
    finally:
        connection.close()


def test_downgrade_is_clean_when_empty_and_refused_with_research_rows(layout):
    path = layout.database_path
    ensure_database(path)
    command.downgrade(alembic_config(path), "0006")
    assert not (TABLES & _names(path, "table"))
    command.upgrade(alembic_config(path), "head")
    connection = connect_raw(path)
    project = _project(connection)
    connection.execute("INSERT INTO research_packages (public_id, project_id, title, created_at) VALUES (?, ?, 't', ?)",
                       (str(uuid.uuid4()), project, NOW))
    connection.commit()
    connection.close()
    with pytest.raises(RuntimeError, match="cannot downgrade below 0007"):
        command.downgrade(alembic_config(path), "0006")
    assert current_revision(path) == head_revision() and len(_rows(path, "research_packages")) == 1
