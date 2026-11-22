"""Projects API and service (M3.0-A): create, list, detail, edit, archive/unarchive; no deletion."""

from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timezone

import pytest
import sqlalchemy
from fastapi.testclient import TestClient

from app.config import Settings
from app.db.engine import Database
from app.db.schema import ensure_database
from app.main import create_app
from app.projects.service import (
    ProjectConflictError, ProjectNotFoundError, ProjectService, ProjectStatus, public_id_for,
)

BASE = "http://127.0.0.1:8765"
NOW = "2026-11-21T00:00:00.000000Z"


@pytest.fixture
def client(settings, tmp_path):
    with TestClient(create_app(settings, frontend_dist=tmp_path / "no-dist"), base_url=BASE) as value:
        token = value.get("/api/v1/session", headers={"Sec-Fetch-Site": "same-origin"}).json()["token"]
        value.headers["X-Studio-Token"] = token
        yield value


@pytest.fixture
def service(layout):
    ensure_database(layout.database_path)
    database = Database(layout.database_path)
    yield ProjectService(database)
    database.dispose()


def _create(client: TestClient, **body) -> dict:
    response = client.post("/api/v1/projects", json={"name": "GTA VI Hidden Details", **body})
    assert response.status_code == 201, response.text
    return response.json()


# --------------------------------------------------------------------------- create / detail

def test_create_returns_a_uuid_project_with_defaults(client):
    project = _create(client, default_format="short", default_language="en-GB")
    assert str(uuid.UUID(project["id"])) == project["id"]  # canonical public UUID
    assert "internal_id" not in project and "public_id" not in project  # one unambiguous identifier
    assert project | {"id": None, "created_at": None, "updated_at": None} == {
        "id": None, "name": "GTA VI Hidden Details", "status": "active", "origin": "user",
        "default_format": "short", "default_language": "en-GB", "version": 1,
        "created_at": None, "updated_at": None, "archived_at": None,
        "confidential": True, "cloud_opt_in_version": None, "cloud_opt_in_at": None,
    }
    detail = client.get(f"/api/v1/projects/{project['id']}").json()
    assert detail["job_count"] == 0 and detail["ai_usage_count"] == 0 and detail["name"] == project["name"]


def test_names_are_trimmed_and_bounded_and_bodies_are_strict(client):
    assert _create(client, name="  Padded  ")["name"] == "Padded"
    for body in (
        {"name": ""}, {"name": "   "}, {"name": "x" * 201}, {"name": "bad\nname"}, {"name": "zero​width"},
        {"name": "ok", "default_format": "vertical"}, {"name": "ok", "default_language": "english!"},
        {"name": "ok", "status": "archived"}, {"name": "ok", "id": "chosen-id"}, {"name": "ok", "origin": "legacy_unresolved"},
        {},
    ):
        assert client.post("/api/v1/projects", json=body).status_code == 422, body


def test_unknown_project_is_404_and_non_uuid_paths_are_422(client):
    missing = str(uuid.uuid4())
    assert client.get(f"/api/v1/projects/{missing}").status_code == 404
    assert client.patch(f"/api/v1/projects/{missing}", json={"expected_version": 1, "name": "x"}).status_code == 404
    assert client.post(f"/api/v1/projects/{missing}/archive", json={"expected_version": 1}).status_code == 404
    assert client.get("/api/v1/projects/no-such-project").status_code == 422


def test_project_routes_require_the_token_and_a_local_host(client):
    assert TestClient(client.app, base_url=BASE).get("/api/v1/projects").status_code == 401
    response = client.get("/api/v1/projects", headers={"Host": "evil.example"})
    assert response.status_code in (400, 403)


# --------------------------------------------------------------------------- list

def test_list_is_newest_first_filters_by_status_and_pages_without_gaps(client):
    created = [_create(client, name=f"Project {index}")["id"] for index in range(5)]
    first = client.get("/api/v1/projects", params={"limit": 2}).json()
    second = client.get("/api/v1/projects", params={"limit": 2, "cursor": first["next_cursor"]}).json()
    third = client.get("/api/v1/projects", params={"limit": 2, "cursor": second["next_cursor"]}).json()
    seen = [p["id"] for page in (first, second, third) for p in page["projects"]]
    assert sorted(seen) == sorted(created) and len(seen) == len(set(seen)) and third["next_cursor"] is None

    client.post(f"/api/v1/projects/{created[0]}/archive", json={"expected_version": 1})
    archived = client.get("/api/v1/projects", params={"status": "archived"}).json()["projects"]
    active = client.get("/api/v1/projects", params={"status": "active"}).json()["projects"]
    assert [p["id"] for p in archived] == [created[0]] and created[0] not in {p["id"] for p in active}
    assert client.get("/api/v1/projects", params={"status": "deleted"}).status_code == 422
    assert client.get("/api/v1/projects", params={"cursor": "garbage"}).status_code == 422


def test_projects_created_in_the_same_instant_are_neither_skipped_nor_repeated(service):
    instant = datetime(2026, 11, 21, tzinfo=timezone.utc)
    service.clock = lambda: instant
    ids = {service.create(name=f"P{index}").id for index in range(7)}
    seen, after = [], None
    while True:
        page = service.list(limit=3, after=after)
        seen += [p.id for p in page.projects]
        if page.next_after is None:
            break
        after = page.next_after
    assert sorted(seen) == sorted(ids) and len(seen) == 7


# --------------------------------------------------------------------------- edit

def test_rename_and_defaults_use_optimistic_concurrency(client):
    project = _create(client, default_format="short", default_language="en")
    url = f"/api/v1/projects/{project['id']}"
    renamed = client.patch(url, json={"expected_version": 1, "name": "Renamed"}).json()
    assert renamed["name"] == "Renamed" and renamed["version"] == 2 and renamed["default_format"] == "short"

    stale = client.patch(url, json={"expected_version": 1, "name": "Lost update"})
    assert stale.status_code == 409 and "version" in stale.json()["detail"]
    assert client.get(url).json()["name"] == "Renamed"

    cleared = client.patch(url, json={"expected_version": 2, "default_format": None, "default_language": "de"}).json()
    assert cleared["default_format"] is None and cleared["default_language"] == "de" and cleared["name"] == "Renamed"
    assert client.patch(url, json={"expected_version": 3}).status_code == 422  # nothing to change
    assert client.patch(url, json={"expected_version": 3, "name": None}).status_code == 422  # name cannot be cleared
    assert client.patch(url, json={"expected_version": 3, "status": "archived"}).status_code == 422
    assert client.patch(url, json={"name": "no version"}).status_code == 422


# --------------------------------------------------------------------------- archive

def test_archive_is_explicit_reversible_read_only_and_keeps_everything(client):
    project = _create(client)
    url = f"/api/v1/projects/{project['id']}"
    archived = client.post(f"{url}/archive", json={"expected_version": 1}).json()
    assert archived["status"] == "archived" and archived["archived_at"] is not None and archived["version"] == 2

    assert client.post(f"{url}/archive", json={"expected_version": 2}).status_code == 409  # already archived
    assert client.patch(url, json={"expected_version": 2, "name": "x"}).status_code == 409  # read-only
    assert client.post(f"{url}/unarchive", json={"expected_version": 1}).status_code == 409  # stale
    assert client.get(url).status_code == 200  # still there

    restored = client.post(f"{url}/unarchive", json={"expected_version": 2}).json()
    assert restored["status"] == "active" and restored["archived_at"] is None and restored["version"] == 3
    assert client.post(f"{url}/unarchive", json={"expected_version": 3}).status_code == 409  # not archived


def test_there_is_no_delete_route_or_service_method(client):
    project = _create(client)
    url = f"/api/v1/projects/{project['id']}"
    assert client.request("DELETE", url, json={"expected_version": 1}).status_code == 405
    assert client.post(f"{url}/delete", json={"expected_version": 1}).status_code in (404, 405)
    assert client.get(url).status_code == 200
    assert not any(name for name in dir(ProjectService) if "delete" in name or "purge" in name)
    paths = client.app.openapi()["paths"]
    assert not any("delete" in operations for path, operations in paths.items() if path.startswith("/api/v1/projects"))


# --------------------------------------------------------------------------- legacy placeholders and attribution

def test_legacy_placeholders_are_reachable_renamable_and_counted(service, layout):
    internal = "Legacy Project 7"
    connection = sqlite3.connect(layout.database_path)
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("INSERT INTO projects (id, public_id, name, status, origin, version, created_at, updated_at) "
                       "VALUES (?, ?, 'Unresolved legacy project', 'active', 'legacy_unresolved', 1, ?, ?)",
                       (internal, public_id_for(internal), NOW, NOW))
    connection.execute("INSERT INTO jobs (id, type, status, retry_policy, created_at, project_id) "
                       "VALUES ('job-1', 'system.backup', 'succeeded', 'resume', ?, ?)", (NOW, internal))
    connection.commit()
    connection.close()
    public = public_id_for(internal)

    detail = service.get(public)
    assert detail.origin.value == "legacy_unresolved" and detail.job_count == 1 and detail.internal_id == internal
    with pytest.raises(ProjectNotFoundError):
        service.get(internal)  # the service never resolves a raw internal ID
    renamed = service.update(public, expected_version=1, name="Adopted")
    assert renamed.name == "Adopted" and renamed.id == public and renamed.internal_id == internal
    assert renamed.origin.value == "legacy_unresolved"  # provenance is never rewritten
    archived = service.archive(public, expected_version=2)
    assert archived.status is ProjectStatus.ARCHIVED and service.get(public).job_count == 1


def test_jobs_can_reference_existing_projects_only(service, layout):
    from app.jobs.queue import JobQueue

    project = service.create(name="With jobs")
    queue = JobQueue(service.database)
    job = queue.enqueue("system.backup", retry_policy="resume", project_id=project.internal_id)
    assert service.get(project.id).job_count == 1 and job.project_id == project.internal_id
    with pytest.raises(Exception, match="FOREIGN KEY"):
        queue.enqueue("system.backup", retry_policy="resume", project_id="not-a-project")
    with pytest.raises(Exception, match="FOREIGN KEY"):  # the public ID is not the foreign key
        queue.enqueue("system.backup", retry_policy="resume", project_id=project.id)
    service.archive(project.id, expected_version=1)
    assert queue.get(job.id).project_id == project.internal_id  # archiving touches no job


def test_service_errors(service):
    with pytest.raises(ProjectNotFoundError):
        service.get("missing")
    project = service.create(name="P")
    with pytest.raises(ProjectConflictError):
        service.update(project.id, expected_version=9, name="Q")
    with pytest.raises(ValueError):
        service.update(project.id, expected_version=1)
    with pytest.raises(ValueError):
        service.list(limit=0)


def test_projects_make_no_network_or_provider_calls(client):
    # Real httpx transports are refused for every test (conftest ``no_real_network``).
    project = _create(client)
    client.patch(f"/api/v1/projects/{project['id']}", json={"expected_version": 1, "name": "Q"})
    client.post(f"/api/v1/projects/{project['id']}/archive", json={"expected_version": 2})
    assert client.get("/api/v1/projects").status_code == 200
    with Database(client.app.state.database.path).read() as session:  # no job was queued either
        assert session.execute(sqlalchemy.text("SELECT count(*) FROM jobs")).scalar_one() == 0
        assert session.execute(sqlalchemy.text("SELECT count(*) FROM ai_usage")).scalar_one() == 0


def test_openapi_documents_strict_project_schemas(client):
    schemas = client.app.openapi()["components"]["schemas"]
    for name in ("ProjectCreateIn", "ProjectUpdateIn", "ProjectVersionIn"):
        assert schemas[name].get("additionalProperties") is False
    assert set(schemas["ProjectOut"]["properties"]) >= {"id", "name", "status", "origin", "version", "archived_at"}
