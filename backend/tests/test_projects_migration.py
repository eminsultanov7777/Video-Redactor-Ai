"""Migration 0005: projects table and exact preservation of legacy ``project_id`` attribution (M3.0-A)."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest
from alembic import command

from app import cli
from app.db.backup import BackupVerificationError, verify_backup
from app.db.engine import connect_raw
from app.db.schema import alembic_config, current_revision, ensure_database, head_revision
from app.jobs.runtime import job_directory
from app.projects.service import public_id_for
from app.db.models import Job
from tests.test_ai_schema import NOW, insert_usage, seed_registry
from tests.test_db_baseline import check_constraint_names, model_check_constraint_names, schema_differences

#: Deliberately awkward but valid legacy values: none of them may be normalised, trimmed or re-cased.
UNUSUAL_IDS = [
    "Legacy Project",          # space and capitals
    "legacy project",          # differs only by case: must stay a distinct project
    " padded ",                # leading/trailing spaces
    "proj/ä-ü-ß",             # path separator and non-ASCII (job folder layout is unchanged)
    "12345",                   # numeric-looking text
    "x" * 40,                  # the full declared width
    "quote'and\"double",       # SQL quoting characters
    "",                        # empty string is a value, not NULL
]


def _job(connection: sqlite3.Connection, job_id: str, project_id: str | None, **extra: str) -> None:
    connection.execute(
        "INSERT INTO jobs (id, type, status, retry_policy, created_at, project_id, retry_of) "
        "VALUES (?, 'demo.no_retry', 'failed', 'fail', ?, ?, ?)",
        (job_id, NOW, project_id, extra.get("retry_of")))


def _at_0004(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    command.upgrade(alembic_config(path), "0004")
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA foreign_keys = ON")
    seed_registry(connection)
    return connection


def _rows(connection: sqlite3.Connection, table: str) -> list[tuple]:
    return connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()


def _indexes(connection: sqlite3.Connection, table: str) -> set[tuple[str, tuple[str, ...]]]:
    result = set()
    for _seq, name, *_ in connection.execute(f"PRAGMA index_list('{table}')"):
        columns = tuple(info[2] for info in connection.execute(f"PRAGMA index_info('{name}')"))
        result.add((name if not name.startswith("sqlite_autoindex_") else "auto", columns))
    return result


def _state(path: Path) -> dict[str, object]:
    connection = sqlite3.connect(path)
    try:
        return {table: _rows(connection, table) for table in ("jobs", "ai_usage", "job_steps", "job_logs")}
    finally:
        connection.close()


def _projects(path: Path) -> dict[str, tuple]:
    connection = sqlite3.connect(path)
    try:
        return {row[0]: row[1:] for row in connection.execute(
            "SELECT id, name, status, origin, version, archived_at FROM projects")}
    finally:
        connection.close()


def _upgrade(layout) -> None:
    assert cli.main(["db", "upgrade"]) == 0
    assert current_revision(layout.database_path) == head_revision() == "0006"


def _assert_schema_and_integrity(path: Path) -> None:
    assert schema_differences(path) == []
    assert check_constraint_names(path) == model_check_constraint_names()
    connection = connect_raw(path)
    try:
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        for table in ("jobs", "ai_usage"):
            (fk,) = [row for row in connection.execute(f"PRAGMA foreign_key_list('{table}')") if row[2] == "projects"]
            assert fk[3:7] == ("project_id", "id", "NO ACTION", "RESTRICT")  # from, to, on_update, on_delete
    finally:
        connection.close()


# --------------------------------------------------------------------------- fresh and empty

def test_fresh_database_has_projects_and_restrictive_foreign_keys(layout):
    ensure_database(layout.database_path)
    assert current_revision(layout.database_path) == head_revision()
    _assert_schema_and_integrity(layout.database_path)
    assert _projects(layout.database_path) == {}


def test_existing_m2_database_without_attribution_upgrades_without_placeholders(layout, settings):
    connection = _at_0004(layout.database_path)
    _job(connection, "job-system", None)
    insert_usage(connection, usage_id="u-system", idempotency_key="u-system", job_id="job-system")
    connection.commit()
    connection.close()
    before = _state(layout.database_path)

    _upgrade(layout)
    assert _state(layout.database_path) == before
    assert _projects(layout.database_path) == {}  # NULL stays unassigned; no project is invented
    _assert_schema_and_integrity(layout.database_path)


# --------------------------------------------------------------------------- legacy attribution

def test_legacy_ids_only_in_jobs_only_in_usage_and_shared_are_preserved_exactly(layout, settings):
    connection = _at_0004(layout.database_path)
    _job(connection, "job-a1", "jobs-only")
    _job(connection, "job-a2", "jobs-only")
    _job(connection, "job-shared", "shared")
    _job(connection, "job-null", None)
    _job(connection, "job-retry", "jobs-only", retry_of="job-a1")
    connection.execute("INSERT INTO job_steps (job_id, name, status, started_at) VALUES ('job-a1', 's1', 'succeeded', ?)",
                       (NOW,))
    connection.execute("INSERT INTO job_logs (job_id, ts, level, message_redacted) VALUES ('job-a1', ?, 'info', 'kept')",
                       (NOW,))
    insert_usage(connection, usage_id="u1", idempotency_key="u1", project_id="usage-only")
    insert_usage(connection, usage_id="u2", idempotency_key="u2", project_id="shared", job_id="job-shared")
    insert_usage(connection, usage_id="u3", idempotency_key="u3", project_id=None, job_id="job-null")
    connection.commit()
    connection.close()
    before = _state(layout.database_path)

    _upgrade(layout)

    assert _state(layout.database_path) == before  # every row, every column, unchanged
    projects = _projects(layout.database_path)
    assert set(projects) == {"jobs-only", "usage-only", "shared"}  # one per distinct value, shared once
    assert all(value == ("Unresolved legacy project", "active", "legacy_unresolved", 1, None)
               for value in projects.values())
    _assert_schema_and_integrity(layout.database_path)


def test_unusual_non_uuid_legacy_ids_are_kept_byte_for_byte(layout, settings):
    connection = _at_0004(layout.database_path)
    for index, value in enumerate(UNUSUAL_IDS):
        _job(connection, f"job-{index}", value)
        insert_usage(connection, usage_id=f"u-{index}", idempotency_key=f"u-{index}", project_id=value)
    connection.commit()
    connection.close()
    before = _state(layout.database_path)

    _upgrade(layout)

    assert _state(layout.database_path) == before
    assert sorted(_projects(layout.database_path)) == sorted(UNUSUAL_IDS)
    connection = sqlite3.connect(layout.database_path)
    try:  # each job joins to the placeholder whose ID is byte-identical to its legacy value
        joined = connection.execute(
            "SELECT j.project_id, p.id FROM jobs j JOIN projects p ON p.id = j.project_id").fetchall()
        assert len(joined) == len(UNUSUAL_IDS)
        assert all(left == right and type(right) is str for left, right in joined)
    finally:
        connection.close()
    _assert_schema_and_integrity(layout.database_path)


def test_job_folders_still_resolve_to_the_same_place(layout, settings):
    connection = _at_0004(layout.database_path)
    _job(connection, "job-legacy", "legacy-1")
    _job(connection, "job-system", None)
    connection.commit()
    connection.close()
    step_file = layout.resolve_inside("projects/legacy-1/job-legacy/steps/out.bin")
    step_file.parent.mkdir(parents=True)
    step_file.write_bytes(b"kept")
    expected = {job_id: job_directory(layout, Job(id=job_id, project_id=project))
                for job_id, project in (("job-legacy", "legacy-1"), ("job-system", None))}

    _upgrade(layout)

    connection = sqlite3.connect(layout.database_path)
    try:
        rows = dict(connection.execute("SELECT id, project_id FROM jobs"))
    finally:
        connection.close()
    for job_id, directory in expected.items():
        assert job_directory(layout, Job(id=job_id, project_id=rows[job_id])) == directory
    assert step_file.read_bytes() == b"kept"  # nothing was moved or deleted


def test_indexes_unique_constraints_and_checks_survive_the_rebuild(layout, settings):
    connection = _at_0004(layout.database_path)
    _job(connection, "job-1", "legacy")
    connection.commit()
    before = {table: _indexes(connection, table) for table in ("jobs", "ai_usage", "job_steps", "job_logs")}
    connection.close()

    _upgrade(layout)

    connection = connect_raw(layout.database_path)
    try:
        after = {table: _indexes(connection, table) for table in before}
        assert after["jobs"] == before["jobs"] | {("ix_jobs_project_id_created_at", ("project_id", "created_at"))}
        assert {k: v for k, v in after.items() if k != "jobs"} == {k: v for k, v in before.items() if k != "jobs"}
        # unique idempotency key, CHECK constraints and the jobs->jobs retry link still hold
        connection.execute("UPDATE jobs SET idempotency_key='k' WHERE id='job-1'")
        _job(connection, "job-2", None)
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            connection.execute("UPDATE jobs SET idempotency_key='k' WHERE id='job-2'")
        with pytest.raises(sqlite3.IntegrityError, match="ck_jobs_status"):
            connection.execute("UPDATE jobs SET status='bogus' WHERE id='job-2'")
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            connection.execute("UPDATE jobs SET retry_of='missing' WHERE id='job-2'")
        connection.rollback()
    finally:
        connection.close()


# --------------------------------------------------------------------------- no deletion, no cascade

def test_projects_cannot_be_deleted_while_referenced_and_nothing_cascades(layout, settings):
    connection = _at_0004(layout.database_path)
    _job(connection, "job-1", "legacy")
    insert_usage(connection, usage_id="u1", idempotency_key="u1", project_id="legacy", job_id="job-1")
    connection.commit()
    connection.close()
    _upgrade(layout)

    connection = connect_raw(layout.database_path)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            connection.execute("DELETE FROM projects WHERE id='legacy'")
        connection.rollback()
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            connection.execute("UPDATE projects SET id='renamed' WHERE id='legacy'")
        connection.rollback()
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            _job(connection, "job-orphan", "no-such-project")
        connection.rollback()
        assert connection.execute("SELECT count(*) FROM jobs").fetchone() == (1,)
        assert connection.execute("SELECT count(*) FROM ai_usage").fetchone() == (1,)
        assert connection.execute("SELECT count(*) FROM projects").fetchone() == (1,)
    finally:
        connection.close()


# --------------------------------------------------------------------------- failure and backup

def test_a_non_text_legacy_value_stops_the_migration_before_any_change(layout, settings):
    connection = _at_0004(layout.database_path)
    _job(connection, "job-text", "legacy")
    connection.execute("UPDATE jobs SET project_id = x'00ff' WHERE id='job-text'")  # a BLOB cannot be kept exactly
    connection.commit()
    connection.close()
    before = _state(layout.database_path)

    with pytest.raises(RuntimeError, match="not stored as text"):
        cli.main(["db", "upgrade"])

    assert current_revision(layout.database_path) == "0004"
    assert _state(layout.database_path) == before
    connection = sqlite3.connect(layout.database_path)
    try:
        assert not connection.execute("SELECT 1 FROM sqlite_master WHERE name='projects'").fetchone()
    finally:
        connection.close()
    (backup,) = layout.folder("backups").glob("*.sqlite")
    assert verify_backup(backup).revision == "0004"


def test_existing_foreign_key_violations_stop_the_migration(layout, settings):
    connection = _at_0004(layout.database_path)
    connection.execute("PRAGMA foreign_keys = OFF")
    connection.execute("INSERT INTO job_logs (job_id, ts, level, message_redacted) VALUES ('ghost', ?, 'info', 'x')",
                       (NOW,))
    connection.commit()
    connection.close()

    with pytest.raises(BackupVerificationError):  # the pre-upgrade backup already refuses it
        cli.main(["db", "upgrade"])
    with pytest.raises(RuntimeError, match="foreign key violations"):  # and so does the migration itself
        command.upgrade(alembic_config(layout.database_path), "head")
    assert current_revision(layout.database_path) == "0004"


def test_a_failed_verification_rolls_the_whole_revision_back(layout, settings, monkeypatch):
    import alembic.op
    from contextlib import contextmanager

    connection = _at_0004(layout.database_path)
    _job(connection, "job-1", "legacy")
    connection.commit()
    connection.close()
    before = _state(layout.database_path)
    real_batch = alembic.op.batch_alter_table

    @contextmanager
    def lossy_batch(table, **kwargs):  # simulate a rebuild that lost attribution
        with real_batch(table, **kwargs) as batch:
            yield batch
        if table == "jobs":
            alembic.op.get_bind().exec_driver_sql("UPDATE jobs SET project_id = NULL")

    monkeypatch.setattr(alembic.op, "batch_alter_table", lossy_batch)
    with pytest.raises(RuntimeError, match="legacy attribution verification failed.*jobs: 1 row"):
        command.upgrade(alembic_config(layout.database_path), "head")

    assert current_revision(layout.database_path) == "0004"
    assert _state(layout.database_path) == before
    connection = sqlite3.connect(layout.database_path)
    try:
        names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master")}
        assert "projects" not in names and not {n for n in names if n.startswith("_alembic_tmp")}
    finally:
        connection.close()


def test_backup_written_before_upgrade_restores_the_pre_migration_database(layout, settings):
    connection = _at_0004(layout.database_path)
    _job(connection, "job-1", "legacy")
    insert_usage(connection, usage_id="u1", idempotency_key="u1", project_id="usage-legacy")
    connection.commit()
    connection.close()
    before = _state(layout.database_path)

    _upgrade(layout)
    (backup,) = layout.folder("backups").glob("*.sqlite")
    report = verify_backup(backup)
    assert report.revision == "0004" and report.row_counts["jobs"] == 1 and "projects" not in report.row_counts

    # Manual restore (copy the verified backup back), then upgrade again: same result, deterministic.
    first = _projects(layout.database_path)
    for suffix in ("-wal", "-shm"):
        Path(str(layout.database_path) + suffix).unlink(missing_ok=True)
    shutil.copyfile(backup, layout.database_path)
    assert current_revision(layout.database_path) == "0004" and _state(layout.database_path) == before
    _upgrade(layout)
    assert _state(layout.database_path) == before
    assert {k: v[:4] for k, v in _projects(layout.database_path).items()} == {k: v[:4] for k, v in first.items()}


# --------------------------------------------------------------------------- downgrade

def test_downgrade_keeps_attribution_and_refuses_to_drop_user_projects(layout, settings):
    connection = _at_0004(layout.database_path)
    _job(connection, "job-1", "legacy")
    connection.commit()
    connection.close()
    _upgrade(layout)

    connection = connect_raw(layout.database_path)
    connection.execute("INSERT INTO projects (id, public_id, name, status, origin, version, created_at, updated_at) "
                       "VALUES ('user-made', ?, 'Mine', 'active', 'user', 1, ?, ?)", (public_id_for("user-made"), NOW, NOW))
    connection.commit()
    connection.close()
    with pytest.raises(RuntimeError, match="user-created or modified project"):
        command.downgrade(alembic_config(layout.database_path), "0004")
    assert current_revision(layout.database_path) == head_revision()
    assert "user-made" in _projects(layout.database_path)

    connection = connect_raw(layout.database_path)
    connection.execute("DELETE FROM projects WHERE id='user-made'")  # test cleanup, not migration behaviour
    connection.commit()
    connection.close()
    command.downgrade(alembic_config(layout.database_path), "0004")
    connection = sqlite3.connect(layout.database_path)
    try:
        assert connection.execute("SELECT project_id FROM jobs").fetchall() == [("legacy",)]
        assert not connection.execute("SELECT 1 FROM sqlite_master WHERE name='projects'").fetchone()
    finally:
        connection.close()
    command.upgrade(alembic_config(layout.database_path), "head")
    assert set(_projects(layout.database_path)) == {"legacy"}
    _assert_schema_and_integrity(layout.database_path)


# --------------------------------------------------------------------------- custom triggers (unsupported)

@pytest.mark.parametrize("table", ["jobs", "ai_usage"])
def test_a_custom_trigger_on_a_rebuilt_table_stops_the_migration_before_any_change(layout, settings, table):
    connection = _at_0004(layout.database_path)
    _job(connection, "job-1", "legacy")
    insert_usage(connection, usage_id="u1", idempotency_key="u1", project_id="legacy", job_id="job-1")
    connection.execute(f"CREATE TRIGGER custom_audit AFTER UPDATE ON {table} BEGIN SELECT 1; END")
    connection.commit()
    schema_before = connection.execute("SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY name").fetchall()
    connection.close()
    before = _state(layout.database_path)

    with pytest.raises(RuntimeError, match="custom trigger"):
        cli.main(["db", "upgrade"])

    assert current_revision(layout.database_path) == "0004"
    assert _state(layout.database_path) == before
    connection = sqlite3.connect(layout.database_path)
    try:  # schema byte-identical: trigger kept, no projects table, no temporary rebuild table
        assert connection.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY name").fetchall() == schema_before
    finally:
        connection.close()
    (backup,) = layout.folder("backups").glob("*.sqlite")
    assert verify_backup(backup).revision == "0004"


# --------------------------------------------------------------------------- custom index definitions

def _sqlite_master(path: Path) -> list[tuple]:
    connection = sqlite3.connect(path)
    try:
        return connection.execute("SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name").fetchall()
    finally:
        connection.close()


@pytest.mark.parametrize(("table", "ddl"), [
    ("jobs", "CREATE UNIQUE INDEX custom_nocase ON jobs(type COLLATE NOCASE)"),
    ("jobs", "CREATE INDEX custom_desc ON jobs(type DESC)"),
    ("ai_usage", "CREATE UNIQUE INDEX custom_nocase ON ai_usage(gateway_request_id COLLATE NOCASE)"),
    ("ai_usage", "CREATE INDEX custom_desc ON ai_usage(purpose COLLATE NOCASE DESC)"),
], ids=["jobs-unique-nocase", "jobs-desc", "usage-unique-nocase", "usage-nocase-desc"])
def test_a_custom_index_the_rebuild_would_weaken_stops_the_migration(layout, settings, table, ddl):
    connection = _at_0004(layout.database_path)
    _job(connection, "job-1", "legacy")
    insert_usage(connection, usage_id="u1", idempotency_key="u1", project_id="legacy", job_id="job-1")
    connection.execute(ddl)
    connection.commit()
    connection.close()
    schema_before, before = _sqlite_master(layout.database_path), _state(layout.database_path)

    with pytest.raises(RuntimeError, match=rf"{table}: index definition\(s\) \['custom_\w+'\] would not survive"):
        cli.main(["db", "upgrade"])

    assert current_revision(layout.database_path) == "0004"
    assert _sqlite_master(layout.database_path) == schema_before  # COLLATE/DESC kept, nothing half-migrated
    assert _state(layout.database_path) == before
    (backup,) = layout.folder("backups").glob("*.sqlite")
    assert verify_backup(backup).revision == "0004"


def test_a_custom_unique_index_is_kept_and_independently_enforced(layout, settings):
    connection = _at_0004(layout.database_path)
    _job(connection, "job-1", "legacy")
    connection.execute("CREATE UNIQUE INDEX custom_unique_type ON jobs(type)")
    connection.commit()
    connection.close()

    _upgrade(layout)

    connection = connect_raw(layout.database_path)
    try:
        flags = {row[1]: (row[2], row[4]) for row in connection.execute("PRAGMA index_list('jobs')")}
        assert flags["custom_unique_type"] == (1, 0)  # still UNIQUE, still a full index
        key = [(row[2], row[3], row[4]) for row in connection.execute("PRAGMA index_xinfo('custom_unique_type')")
               if row[5] == 1]
        assert key == [("type", 0, "BINARY")]
        # A distinct job ID with a duplicate type: only the custom index can reject this row.
        duplicate = ("INSERT INTO jobs (id, type, status, retry_policy, created_at) "
                     "VALUES ('job-2', 'demo.no_retry', 'failed', 'fail', ?)")
        with pytest.raises(sqlite3.IntegrityError, match=r"UNIQUE constraint failed: jobs\.type"):
            connection.execute(duplicate, (NOW,))
        connection.rollback()
        connection.execute("BEGIN")
        connection.execute("DROP INDEX custom_unique_type")
        connection.execute(duplicate, (NOW,))  # accepted once the custom index is gone: it was the cause
        connection.rollback()
    finally:
        connection.close()


def test_a_custom_partial_unique_index_is_kept_and_enforced_only_for_its_predicate(layout, settings):
    connection = _at_0004(layout.database_path)
    _job(connection, "job-1", "legacy")
    connection.execute("CREATE UNIQUE INDEX custom_partial ON jobs(type) WHERE status = 'running'")
    connection.commit()
    connection.close()

    _upgrade(layout)

    connection = connect_raw(layout.database_path)
    try:
        flags = {row[1]: (row[2], row[4]) for row in connection.execute("PRAGMA index_list('jobs')")}
        assert flags["custom_partial"] == (1, 1)
        partial_sql = connection.execute("SELECT sql FROM sqlite_master WHERE name='custom_partial'").fetchone()[0]
        assert "WHERE status = 'running'" in partial_sql
        insert = ("INSERT INTO jobs (id, type, status, retry_policy, created_at, lease_owner, lease_expires_at) "
                  "VALUES (?, 'demo.no_retry', ?, 'fail', ?, 'w', ?)")
        connection.execute(insert, ("job-2", "failed", NOW, NOW))  # outside the predicate: allowed
        connection.execute(insert, ("job-3", "running", NOW, NOW))
        with pytest.raises(sqlite3.IntegrityError, match=r"UNIQUE constraint failed: jobs\.type"):
            connection.execute(insert, ("job-4", "running", NOW, NOW))
        connection.rollback()
    finally:
        connection.close()
