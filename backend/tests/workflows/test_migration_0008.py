"""Migration 0008 (M3.1-A): upgrade with data, rebuilds with trigger recreation, preflight refusals, FK integrity,
confidential defaults, and the downgrade with its guards."""

from __future__ import annotations

import importlib.util
import sqlite3
import uuid
from pathlib import Path

import pytest
from alembic import command

from app.db.engine import connect_raw
from app.db.schema import alembic_config, current_revision, ensure_database, head_revision
from tests.test_db_baseline import check_constraint_names, model_check_constraint_names, schema_differences

VERSIONS = Path(__file__).resolve().parents[2] / "app" / "db" / "migrations" / "versions"
_spec = importlib.util.spec_from_file_location("m0008_under_test", VERSIONS / "0008_workflow_foundation.py")
M0008 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M0008)

NOW = "2026-11-22T00:00:00.000000Z"
SHA = "a" * 64
NEW_TABLES = set(M0008.NEW_TABLES)


def _uuid() -> str:
    return str(uuid.uuid4())


def _connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _master(path: Path) -> list[tuple]:
    connection = sqlite3.connect(path)
    try:
        return connection.execute("SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name").fetchall()
    finally:
        connection.close()


def _rows(path: Path, table: str, columns: tuple[str, ...] | None = None) -> list[tuple]:
    connection = sqlite3.connect(path)
    try:
        selected = ", ".join(columns) if columns else "*"
        return connection.execute(f"SELECT {selected} FROM {table} ORDER BY 1").fetchall()
    finally:
        connection.close()


def _triggers(path: Path) -> dict[str, str]:
    connection = sqlite3.connect(path)
    try:
        return dict(connection.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'"))
    finally:
        connection.close()


def seed_0007(path: Path) -> dict[str, int]:
    """A 0007 database with one of everything the rebuilds must carry over."""
    connection = _connect(path)
    project_public = _uuid()
    connection.execute("INSERT INTO projects (id, public_id, name, status, origin, version, created_at, updated_at) "
                       "VALUES ('legacy/ä', ?, 'P', 'active', 'user', 1, ?, ?)", (project_public, NOW, NOW))
    source = connection.execute(
        "INSERT INTO sources (public_id, project_id, kind, title, source_category, rights_status, origin_policy, "
        "status, version, created_at, updated_at) VALUES (?, 'legacy/ä', 'text', 't', 'official', 'unknown', "
        "'manual', 'active', 1, ?, ?)", (_uuid(), NOW, NOW)).lastrowid
    snapshot = connection.execute(
        "INSERT INTO source_snapshots (public_id, source_id, version, captured_at, capture_method, content_type, "
        "artifact_path, size_bytes, sha256) VALUES (?, ?, 1, ?, 'manual_text', 'text/plain', 'projects/x/a.txt', 3, ?)",
        (_uuid(), source, NOW, SHA)).lastrowid
    package = connection.execute("INSERT INTO research_packages (public_id, project_id, title, created_at) "
                                 "VALUES (?, 'legacy/ä', 'pkg', ?)", (_uuid(), NOW)).lastrowid
    version = connection.execute(
        "INSERT INTO research_package_versions (public_id, package_id, version, topic, summary, content_sha256, "
        "created_at) VALUES (?, ?, 1, 'topic', 'ü summary', ?, ?)", (_uuid(), package, SHA, NOW)).lastrowid
    claim = connection.execute("INSERT INTO claims (public_id, package_version_id, ordinal, statement, criticality, "
                               "disposition) VALUES (?, ?, 1, 's', 'high', 'supported')", (_uuid(), version)).lastrowid
    for ordinal, (locator_type, locator, excerpt) in enumerate(
            [("text_quote", "abc", SHA), ("char_range", "0:2", SHA), ("section", "Intro", None)], start=1):
        connection.execute(
            "INSERT INTO claim_evidence (public_id, claim_id, snapshot_id, ordinal, relation, locator_type, locator, "
            "excerpt_sha256, snapshot_sha256) VALUES (?, ?, ?, ?, 'supports', ?, ?, ?, ?)",
            (_uuid(), claim, snapshot, ordinal, locator_type, locator, excerpt, SHA))
    plan = connection.execute("INSERT INTO content_plans (public_id, project_id, title, created_at) "
                              "VALUES (?, 'legacy/ä', 'plan', ?)", (_uuid(), NOW)).lastrowid
    plan_version = connection.execute(
        "INSERT INTO content_plan_versions (public_id, plan_id, version, package_version_id, format, angle, outline, "
        "content_sha256, created_at) VALUES (?, ?, 1, ?, 'short', 'a', 'o', ?, ?)",
        (_uuid(), plan, version, SHA, NOW)).lastrowid
    connection.execute("INSERT INTO approvals (public_id, package_version_id, decision, target_sha256, reviewer, note, "
                       "decided_at) VALUES (?, ?, 'approved', ?, 'local_user', 'ok', ?)", (_uuid(), version, SHA, NOW))
    connection.execute("INSERT INTO approvals (public_id, plan_version_id, decision, target_sha256, reviewer, "
                       "decided_at) VALUES (?, ?, 'rejected', ?, 'local_user', ?)", (_uuid(), plan_version, SHA, NOW))
    connection.commit()
    connection.close()
    return {"version": version, "plan_version": plan_version, "claim": claim, "snapshot": snapshot}


@pytest.fixture
def db_0007(layout) -> Path:
    path = layout.database_path
    path.parent.mkdir(parents=True, exist_ok=True)
    command.upgrade(alembic_config(path), "0007")
    seed_0007(path)
    return path


# --------------------------------------------------------------------------- upgrade

def test_fresh_database_matches_the_models_and_has_every_trigger(layout):
    ensure_database(layout.database_path)
    path = layout.database_path
    assert current_revision(path) == head_revision() == "0008"
    assert schema_differences(path) == [] and check_constraint_names(path) == model_check_constraint_names()
    triggers = _triggers(path)
    for name, sql in {**M0008.TRIGGERS_0007, **M0008.WORKFLOW_TRIGGERS}.items():
        assert triggers.get(name) == sql, name
    connection = connect_raw(path)
    try:
        for table in NEW_TABLES:
            assert {row[6] for row in connection.execute(f"PRAGMA foreign_key_list('{table}')")} == {"RESTRICT"}
        for table in ("claim_evidence", "approvals", "research_package_versions", "content_plan_versions"):
            assert {row[6] for row in connection.execute(f"PRAGMA foreign_key_list('{table}')")} == {"RESTRICT"}
    finally:
        connection.close()


def test_upgrade_preserves_every_row_and_recreates_the_rebuilt_tables_triggers(db_0007):
    before = {table: _rows(db_0007, table) for table in ("claim_evidence", "approvals", "research_package_versions",
                                                          "content_plan_versions", "projects", "claims")}
    command.upgrade(alembic_config(db_0007), "head")
    assert current_revision(db_0007) == "0008"
    widths = {table: len(rows[0]) for table, rows in before.items()}
    for table, rows in before.items():
        after = _rows(db_0007, table)
        assert [row[:widths[table]] for row in after] == rows, table
    # New columns: NULL, human origin, confidential.
    assert {row[widths["claim_evidence"]:] for row in _rows(db_0007, "claim_evidence")} == {(None, None)}
    assert {row[widths["approvals"]:] for row in _rows(db_0007, "approvals")} == {(None,) * 5}
    for table in ("research_package_versions", "content_plan_versions"):
        assert {row[widths[table]:] for row in _rows(db_0007, table)} == {("human", None)}
    assert _rows(db_0007, "projects", ("confidential", "cloud_opt_in_version", "cloud_opt_in_at")) == [(1, None, None)]
    assert schema_differences(db_0007) == [] and check_constraint_names(db_0007) == model_check_constraint_names()
    triggers = _triggers(db_0007)
    for table in ("claim_evidence", "approvals", "research_package_versions", "content_plan_versions"):
        for event in ("update", "delete"):
            name = f"trg_{table}_no_{event}"
            assert triggers[name] == M0008.TRIGGERS_0007[name]
    connection = _connect(db_0007)
    try:
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        for statement in ("UPDATE claim_evidence SET locator = 'x'", "DELETE FROM claim_evidence",
                          "UPDATE approvals SET note = 'x'", "DELETE FROM approvals",
                          "UPDATE research_package_versions SET origin = 'agent'",
                          "DELETE FROM content_plan_versions"):
            with pytest.raises(sqlite3.IntegrityError, match="immutable"):
                connection.execute(statement)
    finally:
        connection.close()


def test_index_signatures_after_upgrade(db_0007):
    command.upgrade(alembic_config(db_0007), "head")
    connection = sqlite3.connect(db_0007)
    try:
        def created(table):
            return {row[1]: (row[2], row[4]) for row in connection.execute(f"PRAGMA index_list('{table}')")
                    if row[3] == "c"}
        assert created("claim_evidence") == {"ix_claim_evidence_snapshot_id": (0, 0),
                                             "ix_claim_evidence_extraction_id": (0, 0)}
        assert created("approvals") == {"ix_approvals_package_version_id_decided_at": (0, 0),
                                        "ix_approvals_plan_version_id_decided_at": (0, 0),
                                        "ix_approvals_script_version_id_decided_at": (0, 0)}
        assert created("research_package_versions") == {
            "ix_research_package_versions_created_by_stage_run_id": (1, 0)}
    finally:
        connection.close()


def test_new_check_constraints_hold_after_the_rebuilds(db_0007):
    command.upgrade(alembic_config(db_0007), "head")
    connection = _connect(db_0007)
    try:
        claim = connection.execute("SELECT id FROM claims").fetchone()[0]
        snapshot = connection.execute("SELECT id FROM source_snapshots").fetchone()[0]
        insert = ("INSERT INTO claim_evidence (public_id, claim_id, snapshot_id, ordinal, relation, locator_type, "
                  "locator, snapshot_sha256, extraction_id, extraction_sha256) VALUES (?, ?, ?, ?, 'supports', ?, "
                  "'q', ?, ?, ?)")
        for ordinal, (locator_type, extraction, extraction_sha) in enumerate(
                [("extract_quote", None, None), ("text_quote", None, SHA), ("bogus", None, None)], start=10):
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(insert, (_uuid(), claim, snapshot, ordinal, locator_type, SHA, extraction,
                                            extraction_sha))
        version = connection.execute("SELECT id FROM research_package_versions").fetchone()[0]
        plan_version = connection.execute("SELECT id FROM content_plan_versions").fetchone()[0]
        approval = ("INSERT INTO approvals (public_id, package_version_id, plan_version_id, decision, target_sha256, "
                    "reviewer, decided_at, deterministic_report_sha256) VALUES (?, ?, ?, 'approved', ?, "
                    "'local_user', ?, ?)")
        for package_version_id, plan_version_id, report in [(version, plan_version, None), (None, None, None),
                                                            (version, None, SHA)]:
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(approval, (_uuid(), package_version_id, plan_version_id, SHA, NOW, report))
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            connection.execute("UPDATE projects SET confidential = 0")  # opt-in fields missing
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            connection.execute("UPDATE projects SET confidential = 2")
    finally:
        connection.close()


# --------------------------------------------------------------------------- preflight refusals

@pytest.mark.parametrize("statement, message", [
    ("CREATE TRIGGER custom_audit AFTER INSERT ON claim_evidence BEGIN SELECT 1; END", "triggers differ"),
    ("DROP TRIGGER trg_approvals_no_delete", "triggers differ"),
    ("DROP TRIGGER trg_approvals_no_update; CREATE TRIGGER trg_approvals_no_update BEFORE UPDATE ON approvals "
     "BEGIN SELECT 1; END", "triggers differ"),
    ("CREATE INDEX custom_ix ON approvals (reviewer)", "custom index"),
    ("CREATE INDEX partial_ix ON claim_evidence (locator) WHERE locator_type = 'page'", "partial"),
    ("CREATE INDEX expr_ix ON claim_evidence (lower(locator))", "expression"),
    ("CREATE INDEX desc_ix ON content_plan_versions (created_at DESC)", "ordered/collated"),
    ("CREATE VIEW evidence_view AS SELECT * FROM claim_evidence", "view"),
], ids=["extra-trigger", "missing-trigger", "modified-trigger", "custom-index", "partial-index", "expression-index",
        "desc-index", "view"])
def test_preflight_refuses_before_any_change(db_0007, statement, message):
    connection = sqlite3.connect(db_0007)
    connection.executescript(statement)
    connection.commit()
    connection.close()
    before = _master(db_0007)
    with pytest.raises(Exception, match=message):
        command.upgrade(alembic_config(db_0007), "head")
    assert current_revision(db_0007) == "0007"
    assert _master(db_0007) == before


def test_existing_target_columns_or_tables_are_refused(db_0007):
    connection = sqlite3.connect(db_0007)
    connection.execute("CREATE TABLE workflow_runs (id INTEGER PRIMARY KEY)")
    connection.commit()
    connection.close()
    with pytest.raises(Exception, match="already exist"):
        command.upgrade(alembic_config(db_0007), "head")
    assert current_revision(db_0007) == "0007"


def test_a_failed_rebuild_verification_rolls_everything_back(db_0007, monkeypatch):
    """If a rebuilt table's index signatures differ from the expectation, nothing is kept."""
    import alembic.script.base as script_base

    before = _master(db_0007)
    real_load = script_base.util.load_python_file

    def load(dir_, filename):
        module = real_load(dir_, filename)
        if filename.startswith("0008"):
            original = module.index_signatures
            seen: dict[str, int] = {}

            def lying(table):
                seen[table] = seen.get(table, 0) + 1
                result = original(table)
                return result | {("phantom_ix", 0, 0, ())} if table == "approvals" and seen[table] > 1 else result

            module.index_signatures = lying
        return module

    monkeypatch.setattr(script_base.util, "load_python_file", load)
    with pytest.raises(Exception, match="verification failed"):
        command.upgrade(alembic_config(db_0007), "head")
    assert current_revision(db_0007) == "0007"
    assert _master(db_0007) == before


# --------------------------------------------------------------------------- downgrade

def test_downgrade_restores_the_0007_schema_and_keeps_every_row(db_0007):
    master_0007 = _master(db_0007)
    rows_0007 = {table: _rows(db_0007, table) for table in ("claim_evidence", "approvals", "projects",
                                                             "research_package_versions", "content_plan_versions")}
    command.upgrade(alembic_config(db_0007), "head")
    command.downgrade(alembic_config(db_0007), "0007")
    assert current_revision(db_0007) == "0007"
    assert {table: _rows(db_0007, table) for table in rows_0007} == rows_0007
    triggers = _triggers(db_0007)
    assert triggers == M0008.TRIGGERS_0007
    names = {(kind, name) for kind, name, _t, _s in _master(db_0007) if not name.startswith("sqlite_autoindex")}
    assert names == {(kind, name) for kind, name, _t, _s in master_0007 if not name.startswith("sqlite_autoindex")}
    # The rebuilt tables' CHECKs are the 0007 ones again.
    connection = _connect(db_0007)
    try:
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        sql = dict(connection.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'"))
        assert "extract_quote" not in sql["claim_evidence"] and "script_version_id" not in sql["approvals"]
        assert "confidential" not in sql["projects"] and "origin VARCHAR(8)" not in sql["research_package_versions"]
    finally:
        connection.close()
    command.upgrade(alembic_config(db_0007), "head")  # and up again
    assert current_revision(db_0007) == "0008"


def _workflow_run(connection) -> int:
    package = connection.execute("SELECT id FROM research_packages").fetchone()[0]
    return connection.execute(
        "INSERT INTO workflow_runs (public_id, project_id, topic, format, research_package_id, version, created_at) "
        "VALUES (?, 'legacy/ä', 't', 'short', ?, 1, ?)", (_uuid(), package, NOW)).lastrowid


@pytest.mark.parametrize("fact", ["workflow_run", "cloud_opt_in"])
def test_downgrade_refuses_while_m31_data_exists(db_0007, fact):
    command.upgrade(alembic_config(db_0007), "head")
    connection = _connect(db_0007)
    if fact == "workflow_run":
        _workflow_run(connection)
    else:
        connection.execute("UPDATE projects SET confidential = 0, cloud_opt_in_version = 'cloud-processing-v1', "
                           "cloud_opt_in_at = ?", (NOW,))
    connection.commit()
    connection.close()
    before = _master(db_0007)
    with pytest.raises(Exception, match="cannot downgrade below 0008"):
        command.downgrade(alembic_config(db_0007), "0007")
    assert current_revision(db_0007) == "0008" and _master(db_0007) == before


def test_downgrade_preflight_refuses_a_custom_trigger(db_0007):
    command.upgrade(alembic_config(db_0007), "head")
    connection = sqlite3.connect(db_0007)
    connection.execute("CREATE TRIGGER custom_t AFTER INSERT ON projects BEGIN SELECT 1; END")
    connection.commit()
    connection.close()
    with pytest.raises(Exception, match="triggers differ"):
        command.downgrade(alembic_config(db_0007), "0007")
    assert current_revision(db_0007) == "0008"
