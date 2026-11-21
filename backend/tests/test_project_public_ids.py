"""Path-safe public project IDs (migration 0006, M3.0-A remediation).

Legacy internal IDs are kept exactly (empty string, ``/``, non-ASCII, > 256 characters, quotes, case-only
differences). Every API operation addresses projects by their public UUID instead.
"""

from __future__ import annotations

import shutil
import sqlite3
import uuid
from pathlib import Path

import pytest
from alembic import command
from fastapi.testclient import TestClient

from app import cli
from app.db.backup import verify_backup
from app.db.engine import connect_raw
from app.db.models import Job
from app.db.schema import alembic_config, current_revision, head_revision
from app.jobs.runtime import job_directory
from app.main import create_app
from app.projects.service import PUBLIC_ID_NAMESPACE, public_id_for
from tests.test_ai_schema import NOW, insert_usage, seed_registry
from tests.test_db_baseline import check_constraint_names, model_check_constraint_names, schema_differences

BASE = "http://127.0.0.1:8765"
LONG_ID = "L" * 300
LEGACY_IDS = [
    "",                         # empty string
    "proj/ä-ü-ß",              # path separator and non-ASCII
    LONG_ID,                    # longer than the old 256-character path limit
    "with space",
    "quote'and\"double",
    "CaseSensitive",
    "casesensitive",            # differs only by case
]


def _seed_legacy_m2_database(layout) -> None:
    path = layout.database_path
    path.parent.mkdir(parents=True, exist_ok=True)
    command.upgrade(alembic_config(path), "0004")
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA foreign_keys = ON")
    seed_registry(connection)
    for index, value in enumerate(LEGACY_IDS):
        connection.execute(
            "INSERT INTO jobs (id, type, status, retry_policy, created_at, project_id) "
            "VALUES (?, 'demo.no_retry', 'failed', 'fail', ?, ?)", (f"job-{index}", NOW, value))
        insert_usage(connection, usage_id=f"u-{index}", idempotency_key=f"u-{index}", project_id=value,
                     job_id=f"job-{index}")
    connection.execute("INSERT INTO jobs (id, type, status, retry_policy, created_at) "
                       "VALUES ('job-system', 'system.backup', 'succeeded', 'resume', ?)", (NOW,))
    connection.commit()
    connection.close()


def _attribution(path: Path) -> dict[str, list[tuple]]:
    connection = sqlite3.connect(path)
    try:
        return {
            "jobs": connection.execute("SELECT * FROM jobs ORDER BY id").fetchall(),
            "ai_usage": connection.execute("SELECT * FROM ai_usage ORDER BY id").fetchall(),
        }
    finally:
        connection.close()


def _project_attribution(path: Path) -> dict[str, dict[str, str | None]]:
    connection = sqlite3.connect(path)
    try:
        return {
            "jobs": dict(connection.execute("SELECT id, project_id FROM jobs")),
            "ai_usage": dict(connection.execute("SELECT id, project_id FROM ai_usage")),
        }
    finally:
        connection.close()


def _public_ids(path: Path) -> dict[str, str]:
    connection = sqlite3.connect(path)
    try:
        return dict(connection.execute("SELECT id, public_id FROM projects"))
    finally:
        connection.close()


def _schema_and_project_rows(path: Path) -> tuple[list[tuple], list[tuple]]:
    connection = sqlite3.connect(path)
    try:
        schema = connection.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name").fetchall()
        projects = connection.execute("SELECT * FROM projects ORDER BY id").fetchall()
        return schema, projects
    finally:
        connection.close()


@pytest.fixture
def upgraded(layout, settings):
    _seed_legacy_m2_database(layout)
    before = _attribution(layout.database_path)
    assert cli.main(["db", "upgrade"]) == 0
    assert current_revision(layout.database_path) == head_revision()
    return before


@pytest.fixture
def client(upgraded, settings, tmp_path):
    with TestClient(create_app(settings, frontend_dist=tmp_path / "no-dist"), base_url=BASE) as value:
        value.headers["X-Studio-Token"] = value.get(
            "/api/v1/session", headers={"Sec-Fetch-Site": "same-origin"}).json()["token"]
        yield value


# --------------------------------------------------------------------------- migration

def test_every_project_gets_a_unique_canonical_uuid_derived_from_its_internal_id(upgraded, layout):
    ids = _public_ids(layout.database_path)
    assert sorted(ids) == sorted(LEGACY_IDS)  # internal IDs untouched
    for internal, public in ids.items():
        assert str(uuid.UUID(public)) == public and public == str(uuid.uuid5(PUBLIC_ID_NAMESPACE, internal))
    assert len(set(ids.values())) == len(ids)
    assert _attribution(layout.database_path) == upgraded  # jobs and usage rows byte-identical
    assert schema_differences(layout.database_path) == []
    assert check_constraint_names(layout.database_path) == model_check_constraint_names()


def test_public_id_is_enforced_by_the_database(upgraded, layout):
    connection = connect_raw(layout.database_path)
    try:
        insert = ("INSERT INTO projects (id, public_id, name, status, origin, version, created_at, updated_at) "
                  "VALUES (?, ?, 'x', 'active', 'user', 1, ?, ?)")
        with pytest.raises(sqlite3.IntegrityError, match="NOT NULL"):
            connection.execute(insert, ("p1", None, NOW, NOW))
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            connection.execute(insert, ("p2", public_id_for(""), NOW, NOW))
        for bad in ("not-a-uuid", public_id_for("p3").upper(), public_id_for("p3").replace("-", ""), "../x"):
            with pytest.raises(sqlite3.IntegrityError, match="public_id_format"):
                connection.execute(insert, ("p3", bad, NOW, NOW))
        connection.rollback()
    finally:
        connection.close()


def _folder_outcome(layout, job_id: str, project_id: str | None) -> object:
    try:
        return job_directory(layout, Job(id=job_id, project_id=project_id))
    except OSError as exc:  # some legacy values are not valid Windows folder names (``"``, > 255 chars)
        return type(exc)


def test_job_folders_are_unchanged(upgraded, layout):
    before = {row[0]: row[5] for row in upgraded["jobs"]}  # (id, ..., project_id at column 6)
    connection = sqlite3.connect(layout.database_path)
    try:
        after = dict(connection.execute("SELECT id, project_id FROM jobs"))
    finally:
        connection.close()
    assert after == before
    for job_id, project_id in after.items():
        assert _folder_outcome(layout, job_id, project_id) == _folder_outcome(layout, job_id, before[job_id])
    assert _folder_outcome(layout, "job-1", "proj/ä-ü-ß") == layout.resolve_inside("projects/proj/ä-ü-ß/job-1")
    assert _folder_outcome(layout, "job-system", None) == layout.resolve_inside("projects/_jobs/job-system")


def test_backup_restore_and_replay_reproduce_the_same_public_ids(upgraded, layout):
    first = _public_ids(layout.database_path)
    backups = sorted(layout.folder("backups").glob("*.sqlite"))
    assert len(backups) == 1 and verify_backup(backups[0]).revision == "0004"
    for suffix in ("-wal", "-shm"):
        Path(str(layout.database_path) + suffix).unlink(missing_ok=True)
    shutil.copyfile(backups[0], layout.database_path)
    assert cli.main(["db", "upgrade"]) == 0
    assert _public_ids(layout.database_path) == first
    assert _attribution(layout.database_path) == upgraded


def test_downgrade_and_reupgrade_keep_public_ids_and_guard_against_loss(upgraded, layout):
    first = _public_ids(layout.database_path)
    command.downgrade(alembic_config(layout.database_path), "0005")
    connection = sqlite3.connect(layout.database_path)
    try:
        assert "public_id" not in {row[1] for row in connection.execute("PRAGMA table_info('projects')")}
        assert sorted(row[0] for row in connection.execute("SELECT id FROM projects")) == sorted(LEGACY_IDS)
    finally:
        connection.close()
    command.upgrade(alembic_config(layout.database_path), "head")
    assert _public_ids(layout.database_path) == first

    connection = connect_raw(layout.database_path)  # a public ID that cannot be recomputed must not be dropped
    connection.execute("UPDATE projects SET public_id = ? WHERE id = 'with space'", (str(uuid.uuid4()),))
    connection.commit()
    connection.close()
    with pytest.raises(RuntimeError, match="cannot downgrade below 0006"):
        command.downgrade(alembic_config(layout.database_path), "0005")
    assert current_revision(layout.database_path) == head_revision()  # the whole downgrade rolled back


def test_a_custom_trigger_on_projects_stops_0006_before_any_change(layout, settings):
    _seed_legacy_m2_database(layout)
    command.upgrade(alembic_config(layout.database_path), "0005")
    connection = sqlite3.connect(layout.database_path)
    connection.execute("CREATE TRIGGER custom_projects AFTER UPDATE ON projects BEGIN SELECT 1; END")
    connection.commit()
    schema = connection.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall()
    connection.close()

    with pytest.raises(RuntimeError, match="custom trigger"):
        command.upgrade(alembic_config(layout.database_path), "head")
    assert current_revision(layout.database_path) == "0005"
    connection = sqlite3.connect(layout.database_path)
    try:
        assert connection.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall() == schema
    finally:
        connection.close()


@pytest.mark.parametrize(("unique", "expression"), [(False, "lower(name)"), (True, "lower(hex(id))")])
def test_0006_refuses_expression_indexes_before_any_change(layout, settings, unique, expression):
    _seed_legacy_m2_database(layout)
    command.upgrade(alembic_config(layout.database_path), "0005")
    connection = sqlite3.connect(layout.database_path)
    connection.execute(f"CREATE {'UNIQUE ' if unique else ''}INDEX custom_expr ON projects({expression})")
    connection.commit()
    connection.close()
    before_schema, before_projects = _schema_and_project_rows(layout.database_path)
    before_attribution = _attribution(layout.database_path)

    with pytest.raises(RuntimeError, match="index 'custom_expr'.*No change was made"):
        command.upgrade(alembic_config(layout.database_path), "head")

    assert current_revision(layout.database_path) == "0005"
    assert _schema_and_project_rows(layout.database_path) == (before_schema, before_projects)
    assert _attribution(layout.database_path) == before_attribution


@pytest.mark.parametrize("reference", ['"projects"', "main.[projects]"])
def test_0006_refuses_dependent_views_before_any_change(layout, settings, reference):
    _seed_legacy_m2_database(layout)
    command.upgrade(alembic_config(layout.database_path), "0005")
    connection = sqlite3.connect(layout.database_path)
    connection.execute(f"CREATE VIEW custom_projects_view AS SELECT name FROM {reference}")
    connection.commit()
    connection.close()
    before_schema, before_projects = _schema_and_project_rows(layout.database_path)
    before_attribution = _attribution(layout.database_path)

    with pytest.raises(RuntimeError, match="view 'custom_projects_view'.*No change was made"):
        command.upgrade(alembic_config(layout.database_path), "head")

    assert current_revision(layout.database_path) == "0005"
    assert _schema_and_project_rows(layout.database_path) == (before_schema, before_projects)
    assert _attribution(layout.database_path) == before_attribution


def test_0006_preserves_the_supported_application_index(layout, settings):
    _seed_legacy_m2_database(layout)
    command.upgrade(alembic_config(layout.database_path), "0005")
    connection = sqlite3.connect(layout.database_path)
    before = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND name='ix_projects_status_created_at'").fetchone()
    connection.close()

    command.upgrade(alembic_config(layout.database_path), "head")

    connection = sqlite3.connect(layout.database_path)
    try:
        after = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND name='ix_projects_status_created_at'").fetchone()
        assert before is not None and after is not None
        assert "status, created_at" in after[0]
        assert connection.execute("PRAGMA index_list('projects')").fetchall()
    finally:
        connection.close()


# --------------------------------------------------------------------------- API with legacy internal IDs

def _all_projects(client: TestClient, **params) -> list[dict]:
    seen, cursor = [], None
    while True:
        query = {"limit": 1, **params, **({"cursor": cursor} if cursor else {})}
        response = client.get("/api/v1/projects", params=query)
        assert response.status_code == 200, response.text
        page = response.json()
        seen += page["projects"]
        cursor = page["next_cursor"]
        if cursor is None:
            return seen
        assert str(uuid.UUID(cursor.split("~", 1)[1])) == cursor.split("~", 1)[1]  # cursor holds a public UUID


def test_pagination_reaches_every_legacy_project_with_uuid_cursors(client, layout):
    projects = _all_projects(client)
    expected = {public_id_for(value) for value in LEGACY_IDS}
    assert [p["id"] for p in projects] == sorted(expected, reverse=True)  # same created_at: public ID order
    assert all(p["origin"] == "legacy_unresolved" for p in projects)
    assert not any(value and value in str(projects) for value in LEGACY_IDS)  # raw legacy IDs never surface


@pytest.mark.parametrize("legacy", LEGACY_IDS, ids=["empty", "slash-unicode", "long-300", "space", "quotes",
                                                    "Case", "case"])
def test_detail_rename_archive_unarchive_work_for_every_legacy_id(client, layout, upgraded, legacy):
    public = public_id_for(legacy)
    url = f"/api/v1/projects/{public}"
    detail = client.get(url)
    assert detail.status_code == 200
    assert detail.json()["id"] == public and detail.json()["job_count"] == 1 and detail.json()["ai_usage_count"] == 1

    renamed = client.patch(url, json={"expected_version": 1, "name": "Adopted"}).json()
    assert renamed["name"] == "Adopted" and renamed["version"] == 2 and renamed["id"] == public
    archived = client.post(f"{url}/archive", json={"expected_version": 2}).json()
    assert archived["status"] == "archived" and archived["version"] == 3
    restored = client.post(f"{url}/unarchive", json={"expected_version": 3}).json()
    assert restored["status"] == "active" and restored["version"] == 4

    assert _public_ids(layout.database_path)[legacy] == public  # internal key unchanged and still mapped
    assert _attribution(layout.database_path) == upgraded  # no job or usage row touched


def test_raw_legacy_ids_are_never_accepted_in_paths_or_cursors(client):
    for raw in ("with%20space", "CaseSensitive", "L" * 300, "proj%2F%C3%A4-%C3%BC-%C3%9F"):
        assert client.get(f"/api/v1/projects/{raw}").status_code in (404, 405, 422)
        assert client.post(f"/api/v1/projects/{raw}/archive",
                           json={"expected_version": 1}).status_code in (404, 405, 422)
    for cursor in ("2026-11-21T00:00:00.000000Z~CaseSensitive", "2026-11-21T00:00:00.000000Z~",
                   "2026-11-21T00:00:00.000000Z~" + public_id_for("x").upper()):
        assert client.get("/api/v1/projects", params={"cursor": cursor}).status_code == 422
    params = client.app.openapi()["paths"]["/api/v1/projects/{project_id}"]["get"]["parameters"]
    assert params[0]["schema"]["format"] == "uuid"


def test_job_and_usage_responses_expose_public_ids_not_legacy_keys(client):
    from app.db.engine import connect_raw

    queue = client.app.state.queue
    cancelled_source = queue.enqueue("system.backup", retry_policy="resume", project_id=LEGACY_IDS[1])
    retry_source = queue.enqueue("system.backup", retry_policy="resume", project_id=LEGACY_IDS[2])
    connection = connect_raw(client.app.state.database.path)
    connection.execute("UPDATE jobs SET status='failed', finished_at=? WHERE id=?", (NOW, retry_source.id))
    insert_usage(connection, usage_id="usage-unassigned", idempotency_key="usage-unassigned", project_id=None)
    connection.commit()
    connection.close()

    before_attribution = _project_attribution(client.app.state.database.path)
    public_by_internal = _public_ids(client.app.state.database.path)
    expected = {f"job-{index}": public_by_internal[internal] for index, internal in enumerate(LEGACY_IDS)}
    expected.update({f"u-{index}": public_by_internal[internal] for index, internal in enumerate(LEGACY_IDS)})
    expected[cancelled_source.id] = public_by_internal[LEGACY_IDS[1]]
    expected[retry_source.id] = public_by_internal[LEGACY_IDS[2]]

    def check_job(job: dict, response_text: str) -> None:
        internal_public = expected.get(job["id"])
        assert job["project_id"] == internal_public
        for raw in LEGACY_IDS[1:]:  # the empty legacy ID is represented as a valid public UUID, not a string token
            assert raw not in response_text

    listed_jobs = client.get("/api/v1/jobs", params={"limit": 100})
    assert listed_jobs.status_code == 200
    jobs = listed_jobs.json()["jobs"]
    for row in jobs:
        check_job(row, listed_jobs.text)

    for job_id in ("job-0", cancelled_source.id):
        response = client.get(f"/api/v1/jobs/{job_id}")
        assert response.status_code == 200
        check_job(response.json(), response.text)

    cancelled = client.post(f"/api/v1/jobs/{cancelled_source.id}/cancel", json={})
    assert cancelled.status_code == 200
    check_job(cancelled.json(), cancelled.text)

    retried = client.post(f"/api/v1/jobs/{retry_source.id}/retry", json={})
    assert retried.status_code == 201
    expected[retried.json()["id"]] = public_by_internal[LEGACY_IDS[2]]
    check_job(retried.json(), retried.text)

    created = client.post("/api/v1/jobs", json={"type": "system.backup"})
    assert created.status_code == 201 and created.json()["project_id"] is None
    assert client.get("/api/v1/dashboard").status_code == 200
    dashboard = client.get("/api/v1/dashboard")
    assert dashboard.status_code == 200
    for row in dashboard.json()["recent_jobs"]:
        check_job(row, dashboard.text)

    usage_response = client.get("/api/v1/ai/usage", params={"limit": 100})
    assert usage_response.status_code == 200
    usage_rows = usage_response.json()["usage"]
    for row in usage_rows:
        check_job(row, usage_response.text)
    assert usage_response.json()["next_cursor"] is None
    assert len(usage_rows) == len(before_attribution["ai_usage"])
    assert {row["project_id"] for row in usage_rows if row["project_id"] is not None} == set(
        public_by_internal.values())
    assert next(row for row in usage_rows if row["id"] == "usage-unassigned")["project_id"] is None

    assert {row["project_id"] for row in jobs if row["project_id"]} == set(public_by_internal.values())
    after_attribution = _project_attribution(client.app.state.database.path)
    for table in ("jobs", "ai_usage"):
        for row_id, project_id in before_attribution[table].items():
            assert after_attribution[table][row_id] == project_id


def test_new_projects_get_a_derived_public_id_and_a_separate_internal_key(client, layout):
    created = client.post("/api/v1/projects", json={"name": "Fresh"}).json()
    ids = {public: internal for internal, public in _public_ids(layout.database_path).items()}
    internal = ids[created["id"]]
    assert internal != created["id"] and created["id"] == public_id_for(internal)
    assert str(uuid.UUID(internal)) == internal  # new internal keys are UUIDs too


def test_0006_refuses_an_application_index_name_with_a_changed_definition(layout, settings):
    _seed_legacy_m2_database(layout)
    command.upgrade(alembic_config(layout.database_path), "0005")
    connection = sqlite3.connect(layout.database_path)
    connection.execute("DROP INDEX ix_projects_status_created_at")
    connection.execute(
        "CREATE INDEX ix_projects_status_created_at ON projects(status COLLATE NOCASE, created_at DESC)")
    connection.commit()
    connection.close()
    before_schema, before_projects = _schema_and_project_rows(layout.database_path)

    with pytest.raises(RuntimeError, match="index 'ix_projects_status_created_at'.*No change was made"):
        command.upgrade(alembic_config(layout.database_path), "head")

    assert current_revision(layout.database_path) == "0005"
    assert _schema_and_project_rows(layout.database_path) == (before_schema, before_projects)
