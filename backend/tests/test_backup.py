from __future__ import annotations

import json
import multiprocessing
import sqlite3
import time
from datetime import datetime, timezone

import pytest
from pathlib import Path

from app.db.backup import BackupVerificationError, check_database_file, create_backup, verify_backup
from app.db.engine import connect_raw
from app.db.schema import ensure_database, head_revision


@pytest.fixture
def db_path(layout):
    ensure_database(layout.database_path)
    connection = connect_raw(layout.database_path)
    connection.execute("BEGIN IMMEDIATE")
    for index in range(25):
        connection.execute(
            "INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
            (f"k{index}", json.dumps(index), "2026-11-20T00:00:00.000000Z"),
        )
    connection.execute("COMMIT")
    connection.close()
    return layout.database_path


def test_backup_passes_every_check_and_writes_a_manifest(db_path, layout):
    report = create_backup(db_path, layout.folder("backups"))
    assert report.revision == head_revision()
    assert report.row_counts == {
        "ai_defaults": 0, "ai_models": 0, "ai_providers": 0, "ai_usage": 0,
        "alembic_version": 1, "job_logs": 0, "job_steps": 0, "jobs": 0, "approvals": 0, "claim_evidence": 0, "claims": 0, "content_plan_versions": 0, "content_plans": 0,
        "projects": 0, "research_package_versions": 0, "research_packages": 0, "settings": 25,
        "source_snapshots": 0, "sources": 0,
        "worker_heartbeats": 0,
        "ai_run_authorizations": 0, "fact_check_findings": 0, "fact_check_reports": 0, "script_claim_refs": 0,
        "script_versions": 0, "scripts": 0, "snapshot_extractions": 0, "workflow_runs": 0,
        "workflow_stage_outputs": 0, "workflow_stage_runs": 0,
    }
    manifest = json.loads(open(report.path[:-len(".sqlite")] + ".json", encoding="utf-8").read())
    assert manifest["sha256"] == report.sha256
    assert verify_backup(Path(report.path)).sha256 == report.sha256
    # Self-contained copy: no WAL sidecars are needed to read it.
    assert sqlite3.connect(report.path).execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    staged = [p for p in layout.folder("backups").iterdir() if ".tmp-" in p.name]
    assert staged == []


def test_backups_never_overwrite_each_other(db_path, layout):
    moment = datetime(2026, 11, 20, tzinfo=timezone.utc)
    create_backup(db_path, layout.folder("backups"), now=moment)
    with pytest.raises(FileExistsError):
        create_backup(db_path, layout.folder("backups"), now=moment)


def test_a_corrupted_backup_is_rejected(db_path, layout):
    report = create_backup(db_path, layout.folder("backups"))
    path = Path(report.path)
    data = bytearray(path.read_bytes())
    for offset in range(len(data) // 2, len(data) // 2 + 2048):
        data[offset] ^= 0xFF
    path.write_bytes(bytes(data))
    with pytest.raises(BackupVerificationError):
        verify_backup(path)


def test_a_backup_with_foreign_key_violations_is_rejected(tmp_path):
    path = tmp_path / "fk.sqlite"
    connection = sqlite3.connect(path)
    connection.executescript(
        "CREATE TABLE parent (id INTEGER PRIMARY KEY);"
        "CREATE TABLE child (id INTEGER PRIMARY KEY, parent_id INTEGER REFERENCES parent(id));"
        "INSERT INTO child VALUES (1, 99);"
    )
    connection.commit()
    connection.close()
    with pytest.raises(BackupVerificationError, match="foreign_key_check"):
        check_database_file(path, expected_revision=None, expected_counts=None)


def test_wrong_revision_or_counts_are_rejected(db_path, layout):
    report = create_backup(db_path, layout.folder("backups"))
    path = Path(report.path)
    with pytest.raises(BackupVerificationError, match="revision"):
        check_database_file(path, expected_revision="9999", expected_counts=None)
    with pytest.raises(BackupVerificationError, match="row counts"):
        check_database_file(path, expected_revision=report.revision, expected_counts={"settings": 1})


def _writer(db_path: str, stop, worker: int) -> None:
    from pathlib import Path

    connection = connect_raw(Path(db_path))
    index = 0
    while not stop.is_set():
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            "INSERT INTO settings (key, value_json, updated_at) VALUES (?, '0', '2026-11-20T00:00:00.000000Z')",
            (f"w{worker}-{index}",),
        )
        connection.execute("COMMIT")
        index += 1
    connection.close()


def _settings_count(db_path) -> int:
    connection = sqlite3.connect(db_path)
    try:
        return connection.execute("SELECT count(*) FROM settings").fetchone()[0]
    finally:
        connection.close()


def test_backup_is_a_consistent_snapshot_while_another_process_writes(db_path, layout):
    context = multiprocessing.get_context("spawn")
    stop = context.Event()
    writers = [context.Process(target=_writer, args=(str(db_path), stop, n)) for n in range(2)]
    for process in writers:
        process.start()
    try:
        deadline = time.monotonic() + 60
        while _settings_count(db_path) <= 25:
            assert time.monotonic() < deadline, "writer processes did not start"
            time.sleep(0.05)
        reports = []
        for _ in range(3):
            reports.append(create_backup(db_path, layout.folder("backups")))
            time.sleep(0.1)
    finally:
        stop.set()
        for process in writers:
            process.join(timeout=30)
    assert all(process.exitcode == 0 for process in writers)
    # Each backup verified its own snapshot's counts while writes kept landing between backups.
    counts = [report.row_counts["settings"] for report in reports]
    assert counts == sorted(counts) and counts[0] > 25 and counts[-1] > counts[0]
