"""Database-enforced immutability and transitions of the M3.1 tables (migration 0008 triggers and CHECKs)."""

from __future__ import annotations

import sqlite3
import uuid

import pytest

from tests.workflows.helpers import insert_stage_run, make_world

NOW = "2026-11-22T13:00:00.000000Z"


@pytest.fixture
def world(layout):
    value = make_world(layout)
    yield value
    value.database.dispose()


@pytest.fixture
def run(world):
    from app.workflows.runs import WorkflowService

    view, _ = WorkflowService(world.database, world.layout, enabled=False, clock=world.clock).create_run(
        world.project_id, topic="Alligators", format="short")
    return view


def _ids(world, run, **kwargs):
    stage_run_public, job_id, stage_run_id = insert_stage_run(world, run.id, **kwargs)
    connection = world.raw()
    authorization_id = connection.execute("SELECT authorization_id FROM workflow_stage_runs WHERE id = ?",
                                          (stage_run_id,)).fetchone()[0]
    return connection, stage_run_id, authorization_id, job_id


def test_workflow_runs_change_only_by_version_step_and_abandon_once(world, run):
    connection = world.raw()
    try:
        for statement in ("UPDATE workflow_runs SET topic = 'x'", "UPDATE workflow_runs SET project_id = project_id",
                          "DELETE FROM workflow_runs", "UPDATE workflow_runs SET version = version + 2",
                          "UPDATE workflow_runs SET abandoned_at = '2026-11-22T13:00:00.000000Z'"):
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(statement)
        connection.execute("UPDATE workflow_runs SET version = version + 1, abandoned_at = ?", (NOW,))
        with pytest.raises(sqlite3.IntegrityError, match="abandoned run is final"):
            connection.execute("UPDATE workflow_runs SET version = version + 1, abandoned_at = NULL")
    finally:
        connection.close()


def test_stage_runs_record_error_category_once_and_nothing_else(world, run):
    connection, stage_run_id, _authorization, _job = _ids(world, run)
    try:
        for statement in ("UPDATE workflow_stage_runs SET stage = 'script'", "UPDATE workflow_stage_runs SET job_id = "
                          "job_id", "UPDATE workflow_stage_runs SET input_refs_json = '[]'",
                          "DELETE FROM workflow_stage_runs", "UPDATE workflow_stage_runs SET error_category = NULL"):
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(statement)
        connection.execute("UPDATE workflow_stage_runs SET error_category = 'provider_error:timeout'")
        with pytest.raises(sqlite3.IntegrityError, match="recorded once"):
            connection.execute("UPDATE workflow_stage_runs SET error_category = 'other'")
    finally:
        connection.close()


@pytest.mark.parametrize(("start", "target", "allowed"), [
    ("granted", "consumed", True), ("granted", "revoked", True), ("granted", "dispatched", False),
    ("consumed", "dispatched", True), ("consumed", "revoked", True), ("consumed", "granted", False),
    ("dispatched", "revoked", False), ("dispatched", "consumed", False), ("revoked", "granted", False),
    ("revoked", "consumed", False),
])
def test_authorization_transitions_are_enforced_by_the_database(world, run, start, target, allowed):
    connection, _stage_run, authorization_id, job_id = _ids(
        world, run, authorization_status="consumed" if start in ("consumed",) else "granted")
    try:
        # Bring the row to ``start`` through allowed transitions only.
        if start == "dispatched":
            connection.execute("UPDATE ai_run_authorizations SET status = 'consumed', consumed_by_job_id = ?, "
                               "consumed_at = ? WHERE id = ?", (job_id, NOW, authorization_id))
            connection.execute("UPDATE ai_run_authorizations SET status = 'dispatched', dispatched_at = ? WHERE id = ?",
                               (NOW, authorization_id))
        elif start == "revoked":
            connection.execute("UPDATE ai_run_authorizations SET status = 'revoked', revoked_at = ?, "
                               "revoked_reason = 'x' WHERE id = ?", (NOW, authorization_id))
        values = {
            "consumed": ("status = 'consumed', consumed_by_job_id = ?, consumed_at = ?", (job_id, NOW)),
            "revoked": ("status = 'revoked', revoked_at = ?, revoked_reason = 'cloud_processing_disabled'", (NOW,)),
            "dispatched": ("status = 'dispatched', dispatched_at = ?", (NOW,)),
            "granted": ("status = 'granted', consumed_by_job_id = NULL, consumed_at = NULL, revoked_at = NULL, "
                        "revoked_reason = NULL, dispatched_at = NULL", ()),
        }[target]
        statement = f"UPDATE ai_run_authorizations SET {values[0]} WHERE id = ?"
        if allowed:
            connection.execute(statement, (*values[1], authorization_id))
            assert connection.execute("SELECT status FROM ai_run_authorizations WHERE id = ?",
                                      (authorization_id,)).fetchone() == (target,)
        else:
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(statement, (*values[1], authorization_id))
    finally:
        connection.close()


def test_authorization_facts_and_consumer_are_immutable(world, run):
    connection, _stage_run, authorization_id, job_id = _ids(world, run, authorization_status="consumed")
    try:
        for statement in ("UPDATE ai_run_authorizations SET model_id = 'other'",
                          "UPDATE ai_run_authorizations SET expires_at = '2099-01-01T00:00:00.000000Z'",
                          "UPDATE ai_run_authorizations SET max_attempts = 2", "DELETE FROM ai_run_authorizations"):
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(statement)
        other_job = connection.execute("SELECT id FROM jobs WHERE id <> ?", (job_id,)).fetchone()
        with pytest.raises(sqlite3.IntegrityError):  # dispatching for a different consumer
            connection.execute("UPDATE ai_run_authorizations SET status = 'dispatched', dispatched_at = ?, "
                               "consumed_by_job_id = ? WHERE id = ?",
                               (NOW, other_job[0] if other_job else "job_x", authorization_id))
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):  # dispatched without dispatched_at
            connection.execute("UPDATE ai_run_authorizations SET status = 'dispatched' WHERE id = ?",
                               (authorization_id,))
    finally:
        connection.close()


@pytest.mark.parametrize("table", ["workflow_stage_outputs", "snapshot_extractions", "scripts", "script_versions",
                                   "script_claim_refs", "fact_check_reports", "fact_check_findings"])
def test_record_tables_are_immutable(world, table):
    connection = world.raw()
    try:
        trigger = connection.execute("SELECT sql FROM sqlite_master WHERE name = ?",
                                     (f"trg_{table}_no_update",)).fetchone()
        assert trigger is not None and "immutable" in trigger[0]
        assert connection.execute("SELECT 1 FROM sqlite_master WHERE name = ?",
                                  (f"trg_{table}_no_delete",)).fetchone()
    finally:
        connection.close()


def test_extraction_row_cannot_be_updated_or_deleted(world):
    connection = world.raw()
    try:
        snapshot = connection.execute("SELECT id FROM source_snapshots").fetchone()[0]
        connection.execute("INSERT INTO snapshot_extractions (public_id, snapshot_id, snapshot_sha256, extractor, "
                           "artifact_path, sha256, size_bytes, truncated, created_at) VALUES (?, ?, ?, 'html-text/1', "
                           "'projects/p/e.txt', ?, 1, 0, ?)", (str(uuid.uuid4()), snapshot, "a" * 64, "b" * 64, NOW))
        for statement in ("UPDATE snapshot_extractions SET sha256 = sha256", "DELETE FROM snapshot_extractions"):
            with pytest.raises(sqlite3.IntegrityError, match="immutable"):
                connection.execute(statement)
        for path in ("../x.txt", "projects/../x", "C:/x", "projects\\x"):
            with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
                connection.execute("INSERT INTO snapshot_extractions (public_id, snapshot_id, snapshot_sha256, "
                                   "extractor, artifact_path, sha256, size_bytes, truncated, created_at) VALUES "
                                   "(?, ?, ?, 'html-text/2', ?, ?, 1, 0, ?)",
                                   (str(uuid.uuid4()), snapshot, "a" * 64, path, "b" * 64, NOW))
    finally:
        connection.close()
