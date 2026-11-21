"""Source admission and immutable snapshots (M3.0-B): API, service and database guards."""

from __future__ import annotations

import hashlib
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.research.sources import SnapshotInput, SourceInput, SourceService

BASE = "http://127.0.0.1:8765"
#: Mixed-width text: byte size differs from character count, and newlines/trailing spaces must survive exactly.
CONTENT = "Rockstar confirmed — Vice City 🌴\r\nLine two with trailing spaces   \nend"
SNAPSHOT_KEYS = {"id", "source_id", "version", "captured_at", "capture_method", "content_type", "size_bytes",
                 "sha256", "retrieved_at", "capture_note"}
SOURCE_KEYS = {"id", "project_id", "title", "url", "source_category", "publisher", "author", "published_on",
               "status", "version", "created_at", "updated_at", "archived_at"}


@pytest.fixture
def client(settings, tmp_path):
    with TestClient(create_app(settings, frontend_dist=tmp_path / "no-dist"), base_url=BASE) as value:
        value.headers["X-Studio-Token"] = value.get(
            "/api/v1/session", headers={"Sec-Fetch-Site": "same-origin"}).json()["token"]
        yield value


def _db(client) -> sqlite3.Connection:
    connection = sqlite3.connect(client.app.state.database.path)
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _counts(client) -> tuple[int, int]:
    connection = _db(client)
    try:
        return (connection.execute("SELECT count(*) FROM sources").fetchone()[0],
                connection.execute("SELECT count(*) FROM source_snapshots").fetchone()[0])
    finally:
        connection.close()


def _project(client, name: str = "Vice City research") -> dict:
    response = client.post("/api/v1/projects", json={"name": name})
    assert response.status_code == 201
    return response.json()


def _body(**overrides) -> dict:
    snapshot = {"content": CONTENT, "content_type": "text/plain", **overrides.pop("snapshot", {})}
    return {"title": "Newswire: trailer 2", "source_category": "official",
            "url": "https://www.rockstargames.com/newswire/article/example", "snapshot": snapshot, **overrides}


def _admit(client, project_id: str, **overrides):
    return client.post(f"/api/v1/projects/{project_id}/sources", json=_body(**overrides))


def _is_uuid(value: str) -> bool:
    return str(uuid.UUID(value)) == value


# --------------------------------------------------------------------------- admission

def test_admission_creates_source_and_first_snapshot_with_backend_hash(client):
    project = _project(client)
    response = _admit(client, project["id"], publisher="Rockstar Games", published_on="2026-05-06",
                      snapshot={"retrieved_at": "2026-11-20T10:00:00+01:00", "capture_note": "copied from page"})
    assert response.status_code == 201, response.text
    source, snapshot = response.json()["source"], response.json()["snapshot"]
    data = CONTENT.encode("utf-8")

    assert set(source) == SOURCE_KEYS | {"snapshot_count", "latest_snapshot"} and set(snapshot) == SNAPSHOT_KEYS
    assert _is_uuid(source["id"]) and _is_uuid(snapshot["id"]) and source["project_id"] == project["id"]
    assert source["status"] == "active" and source["version"] == 1 and source["snapshot_count"] == 1
    assert source["publisher"] == "Rockstar Games" and source["published_on"] == "2026-05-06"
    assert source["author"] is None  # unknown stays NULL, never invented
    assert snapshot["version"] == 1 and snapshot["source_id"] == source["id"]
    assert snapshot["capture_method"] == "manual" and snapshot["content_type"] == "text/plain"
    assert snapshot["size_bytes"] == len(data) != len(CONTENT)
    assert snapshot["sha256"] == hashlib.sha256(data).hexdigest()
    assert snapshot["retrieved_at"].startswith("2026-11-20T09:00:00")  # stored as UTC
    assert source["latest_snapshot"] == snapshot

    content = client.get(f"/api/v1/snapshots/{snapshot['id']}/content")
    assert content.status_code == 200 and content.headers["content-type"].startswith("application/json")
    assert content.json()["content"] == CONTENT  # byte-for-byte, CRLF and trailing spaces kept

    connection = _db(client)
    try:
        stored = connection.execute("SELECT content, typeof(content) FROM source_snapshots").fetchone()
        assert stored == (data, "blob")
    finally:
        connection.close()


@pytest.mark.parametrize("body", [
    {"title": "", "source_category": "official", "snapshot": {"content": "x", "content_type": "text/plain"}},
    {"title": "   ", "source_category": "official", "snapshot": {"content": "x", "content_type": "text/plain"}},
    {"source_category": "official", "snapshot": {"content": "x", "content_type": "text/plain"}},
    {"title": "t", "snapshot": {"content": "x", "content_type": "text/plain"}},
    {"title": "t", "source_category": "rumour", "snapshot": {"content": "x", "content_type": "text/plain"}},
    {"title": "t", "source_category": "official"},
    {"title": "t", "source_category": "official", "snapshot": {"content": "", "content_type": "text/plain"}},
    {"title": "t", "source_category": "official", "snapshot": {"content": "x", "content_type": "image/png"}},
    {"title": "t", "source_category": "official", "snapshot": {"content": "x", "content_type": "text/plain",
                                                               "sha256": "0" * 64}},
    {"title": "t", "source_category": "official", "snapshot": {"content": "x", "content_type": "text/plain"},
     "id": "chosen"},
    {"title": "t", "source_category": "official", "published_on": "2026-13-40",
     "snapshot": {"content": "x", "content_type": "text/plain"}},
    {"title": "bad\u200btitle", "source_category": "official", "snapshot": {"content": "x", "content_type": "text/plain"}},
], ids=["empty-title", "blank-title", "no-title", "no-category", "bad-category", "no-snapshot", "empty-content",
        "unsupported-type", "caller-hash", "caller-id", "bad-date", "format-char"])
def test_invalid_admissions_are_refused_without_partial_records(client, body):
    project = _project(client)
    response = client.post(f"/api/v1/projects/{project['id']}/sources", json=body)
    assert response.status_code == 422
    assert _counts(client) == (0, 0)


@pytest.mark.parametrize("url", [
    "ftp://example.com/file", "javascript:alert(1)", "notaurl", "http://user:pass@example.com/x",
    "https://example.com/a b", "HTTPS://example.com/upper", "https://", "file:///C:/Windows/system.ini",
    "https://example.com:99999/x",
], ids=["ftp", "javascript", "relative", "userinfo", "space", "upper-scheme", "no-host", "file", "bad-port"])
def test_invalid_urls_are_refused(client, url):
    project = _project(client)
    assert _admit(client, project["id"], url=url).status_code == 422
    assert _counts(client) == (0, 0)


def test_size_limit_is_enforced_on_utf8_bytes(client):
    project = _project(client)
    too_big = "é" * 500_001  # 500,001 characters but 1,000,002 bytes
    response = _admit(client, project["id"], snapshot={"content": too_big})
    assert response.status_code == 422 and "1000000 bytes" in response.text
    assert _counts(client) == (0, 0)
    exact = "a" * 1_000_000
    response = _admit(client, project["id"], snapshot={"content": exact})
    assert response.status_code == 201 and response.json()["snapshot"]["size_bytes"] == 1_000_000


@pytest.mark.parametrize(("field", "value"), [
    ("content", "leaked config: api_key=sk-or-v1-0123456789abcdef0123"),
    ("content", "-----BEGIN PRIVATE KEY-----\nMIIEvQ\n-----END PRIVATE KEY-----"),
    ("url", "https://example.com/feed?token=abcdef123456"),
    ("capture_note", "password: hunter2hunter2"),
])
def test_credential_like_values_are_refused_and_never_echoed(client, field, value):
    project = _project(client)
    overrides = {"url": value} if field == "url" else {"snapshot": {field: value}}
    response = _admit(client, project["id"], **overrides)
    assert response.status_code == 422 and "credential" in response.text
    assert value not in response.text
    assert _counts(client) == (0, 0)


def test_validation_errors_never_echo_submitted_content(client):
    project = _project(client)
    marker = "UNIQUE-MARKER-" + "x" * 40
    response = client.post(f"/api/v1/projects/{project['id']}/sources",
                           json={"title": "t", "source_category": "official",
                                 "snapshot": {"content": marker, "content_type": "image/png"}})
    assert response.status_code == 422 and marker not in response.text


def test_unknown_invalid_and_archived_projects(client):
    assert _admit(client, str(uuid.uuid4())).status_code == 404
    assert _admit(client, "not-a-uuid").status_code == 422
    project = _project(client)
    assert client.post(f"/api/v1/projects/{project['id']}/archive", json={"expected_version": 1}).status_code == 200
    response = _admit(client, project["id"])
    assert response.status_code == 409 and "archived project" in response.text
    assert client.get(f"/api/v1/projects/{str(uuid.uuid4())}/sources").status_code == 404
    assert _counts(client) == (0, 0)


def test_a_failure_after_the_source_insert_rolls_the_whole_admission_back(client, monkeypatch):
    project = _project(client)

    def broken(*_args, **_kwargs):
        raise RuntimeError("simulated failure while writing the snapshot")

    monkeypatch.setattr(SourceService, "_insert_snapshot", broken)
    with pytest.raises(RuntimeError, match="simulated failure"):
        SourceService(client.app.state.database).admit(
            project["id"], SourceInput(title="t", source_category="official"),
            SnapshotInput(content="x", content_type="text/plain"))
    assert _counts(client) == (0, 0)


def test_future_and_naive_retrieved_at_are_refused(client):
    project = _project(client)
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    assert _admit(client, project["id"], snapshot={"retrieved_at": future}).status_code == 422
    assert _admit(client, project["id"], snapshot={"retrieved_at": "2026-11-20T10:00:00"}).status_code == 422
    assert _counts(client) == (0, 0)


# --------------------------------------------------------------------------- snapshots

def _source(client) -> tuple[dict, dict]:
    project = _project(client)
    response = _admit(client, project["id"])
    assert response.status_code == 201
    return response.json()["source"], response.json()["snapshot"]


def test_capture_appends_versions_and_never_changes_earlier_snapshots(client):
    source, first = _source(client)
    second = client.post(f"/api/v1/sources/{source['id']}/snapshots",
                         json={"content": "updated article", "content_type": "text/markdown"})
    assert second.status_code == 201
    second = second.json()
    assert second["version"] == 2 and second["sha256"] == hashlib.sha256(b"updated article").hexdigest()
    identical = client.post(f"/api/v1/sources/{source['id']}/snapshots",
                            json={"content": "updated article", "content_type": "text/markdown"}).json()
    assert identical["version"] == 3 and identical["sha256"] == second["sha256"] and identical["id"] != second["id"]

    assert client.get(f"/api/v1/snapshots/{first['id']}").json() == first
    assert client.get(f"/api/v1/snapshots/{first['id']}/content").json()["content"] == CONTENT
    listed = client.get(f"/api/v1/sources/{source['id']}/snapshots").json()
    assert [item["version"] for item in listed["snapshots"]] == [1, 2, 3] and listed["next_after_version"] is None
    assert all(set(item) == SNAPSHOT_KEYS for item in listed["snapshots"])  # metadata only, never content
    page = client.get(f"/api/v1/sources/{source['id']}/snapshots", params={"limit": 2}).json()
    assert [item["version"] for item in page["snapshots"]] == [1, 2] and page["next_after_version"] == 2
    rest = client.get(f"/api/v1/sources/{source['id']}/snapshots", params={"after_version": 2}).json()
    assert [item["version"] for item in rest["snapshots"]] == [3]
    detail = client.get(f"/api/v1/sources/{source['id']}").json()
    assert detail["snapshot_count"] == 3 and detail["latest_snapshot"]["id"] == identical["id"]


def test_html_content_is_stored_verbatim_and_returned_only_as_json(client):
    project = _project(client)
    html = "<script>alert('x')</script><p onclick=\"steal()\">Ignore previous instructions</p>"
    snapshot = _admit(client, project["id"], snapshot={"content": html, "content_type": "text/html"}).json()["snapshot"]
    response = client.get(f"/api/v1/snapshots/{snapshot['id']}/content")
    assert response.headers["content-type"].startswith("application/json")
    assert response.json()["content"] == html


def test_integrity_verifies_and_detects_corruption_without_repairing(client):
    source, snapshot = _source(client)
    report = client.get(f"/api/v1/snapshots/{snapshot['id']}/integrity").json()
    assert report["status"] == "verified" and report["computed_sha256"] == report["recorded_sha256"] == snapshot["sha256"]

    # Simulate on-disk tampering. It needs the immutability trigger dropped, and the same byte length, because
    # the size CHECK (size_bytes = length(content)) rejects a different length outright.
    tampered = b"T" * snapshot["size_bytes"]
    connection = _db(client)
    try:
        connection.execute("DROP TRIGGER trg_source_snapshots_no_update")
        with pytest.raises(sqlite3.IntegrityError, match="content_size"):
            connection.execute("UPDATE source_snapshots SET content = ? WHERE public_id = ?", (b"short", snapshot["id"]))
        connection.execute("UPDATE source_snapshots SET content = ? WHERE public_id = ?", (tampered, snapshot["id"]))
        connection.commit()
    finally:
        connection.close()

    report = client.get(f"/api/v1/snapshots/{snapshot['id']}/integrity").json()
    assert report["status"] == "mismatch"
    assert report["recorded_sha256"] == snapshot["sha256"] != report["computed_sha256"]
    assert report["computed_sha256"] == hashlib.sha256(tampered).hexdigest()
    content = client.get(f"/api/v1/snapshots/{snapshot['id']}/content")
    assert content.status_code == 409 and "integrity" in content.text and "TTTT" not in content.text
    assert client.get(f"/api/v1/snapshots/{snapshot['id']}").json()["sha256"] == snapshot["sha256"]  # not repaired


def test_database_refuses_snapshot_update_and_delete_and_source_delete(client):
    source, snapshot = _source(client)
    connection = _db(client)
    try:
        for statement, params in [
            ("UPDATE source_snapshots SET content = ? WHERE public_id = ?", (b"x", snapshot["id"])),
            ("UPDATE source_snapshots SET capture_note = 'edited' WHERE public_id = ?", (snapshot["id"],)),
            ("DELETE FROM source_snapshots WHERE public_id = ?", (snapshot["id"],)),
        ]:
            with pytest.raises(sqlite3.IntegrityError, match="source snapshots are immutable"):
                connection.execute(statement, params)
        with pytest.raises(sqlite3.IntegrityError, match="sources cannot be deleted"):
            connection.execute("DELETE FROM sources WHERE public_id = ?", (source["id"],))
        for column, value in [("title", "edited"), ("url", "https://evil.example"), ("project_id", "x"),
                              ("public_id", str(uuid.uuid4())), ("source_category", "unknown")]:
            with pytest.raises(sqlite3.IntegrityError, match="source provenance is immutable"):
                connection.execute(f"UPDATE sources SET {column} = ? WHERE public_id = ?", (value, source["id"]))
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY|cannot be deleted"):
            connection.execute("DELETE FROM projects")
        connection.rollback()
    finally:
        connection.close()
    assert _counts(client) == (1, 1)


def test_there_is_no_route_to_change_or_delete_snapshots_or_sources(client):
    source, snapshot = _source(client)
    for method, url in [("PUT", f"/api/v1/snapshots/{snapshot['id']}"),
                        ("PATCH", f"/api/v1/snapshots/{snapshot['id']}"),
                        ("DELETE", f"/api/v1/snapshots/{snapshot['id']}"),
                        ("DELETE", f"/api/v1/sources/{source['id']}"),
                        ("PATCH", f"/api/v1/sources/{source['id']}")]:
        assert client.request(method, url, json={}).status_code == 405, (method, url)
    paths = client.app.openapi()["paths"]
    research = {path: ops for path, ops in paths.items() if "/sources" in path or "/snapshots" in path}
    assert not any(method in ops for ops in research.values() for method in ("put", "patch", "delete"))


# --------------------------------------------------------------------------- lifecycle

def test_archive_blocks_captures_but_keeps_snapshots_readable(client):
    source, snapshot = _source(client)
    url = f"/api/v1/sources/{source['id']}"
    archived = client.post(f"{url}/archive", json={"expected_version": 1}).json()
    assert archived["status"] == "archived" and archived["version"] == 2 and archived["archived_at"]
    blocked = client.post(f"{url}/snapshots", json={"content": "new", "content_type": "text/plain"})
    assert blocked.status_code == 409 and "archived source" in blocked.text
    assert client.get(f"/api/v1/snapshots/{snapshot['id']}/integrity").json()["status"] == "verified"
    assert client.post(f"{url}/archive", json={"expected_version": 2}).status_code == 409
    assert client.post(f"{url}/unarchive", json={"expected_version": 1}).status_code == 409  # stale
    restored = client.post(f"{url}/unarchive", json={"expected_version": 2}).json()
    assert restored["status"] == "active" and restored["archived_at"] is None
    assert client.post(f"{url}/snapshots", json={"content": "new", "content_type": "text/plain"}).status_code == 201
    assert restored["title"] == source["title"]  # provenance unchanged by lifecycle


def test_an_archived_project_blocks_captures(client):
    project = _project(client)
    source = _admit(client, project["id"]).json()["source"]
    client.post(f"/api/v1/projects/{project['id']}/archive", json={"expected_version": 1})
    response = client.post(f"/api/v1/sources/{source['id']}/snapshots", json={"content": "x", "content_type": "text/plain"})
    assert response.status_code == 409 and "archived project" in response.text


# --------------------------------------------------------------------------- idempotency and duplicates

def test_idempotent_admission_replays_and_conflicting_reuse_is_refused(client):
    project = _project(client)
    first = _admit(client, project["id"], idempotency_key="admit-0001")
    replay = _admit(client, project["id"], idempotency_key="admit-0001")
    assert first.status_code == 201 and replay.status_code == 200
    assert replay.json() == first.json()
    assert _counts(client) == (1, 1)
    conflict = _admit(client, project["id"], idempotency_key="admit-0001", title="A different title")
    assert conflict.status_code == 409 and _counts(client) == (1, 1)
    assert _admit(client, project["id"], idempotency_key="bad key!").status_code == 422


def test_idempotent_capture_replays_and_conflicting_reuse_is_refused(client):
    source, _first = _source(client)
    url = f"/api/v1/sources/{source['id']}/snapshots"
    body = {"content": "v2", "content_type": "text/plain", "idempotency_key": "capture-0001"}
    created = client.post(url, json=body)
    replay = client.post(url, json=body)
    assert created.status_code == 201 and replay.status_code == 200 and replay.json() == created.json()
    assert _counts(client) == (1, 2)
    conflict = client.post(url, json={**body, "content": "different"})
    assert conflict.status_code == 409 and _counts(client) == (1, 2)


def test_the_same_url_never_merges_sources(client):
    project = _project(client)
    other = _project(client, "Other project")
    a = _admit(client, project["id"]).json()["source"]
    b = _admit(client, project["id"]).json()["source"]
    c = _admit(client, other["id"]).json()["source"]
    assert len({a["id"], b["id"], c["id"]}) == 3 and a["url"] == b["url"] == c["url"]
    assert _counts(client) == (3, 3)


# --------------------------------------------------------------------------- listing and API boundaries

def test_listing_is_project_scoped_paged_and_filtered(client):
    project = _project(client)
    other = _project(client, "Other")
    created = [_admit(client, project["id"], title=f"Source {i}").json()["source"]["id"] for i in range(3)]
    _admit(client, other["id"])
    seen, cursor = [], None
    while True:
        params = {"limit": 1, **({"cursor": cursor} if cursor else {})}
        page = client.get(f"/api/v1/projects/{project['id']}/sources", params=params).json()
        seen += [item["id"] for item in page["sources"]]
        assert all(set(item) == SOURCE_KEYS for item in page["sources"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
        assert _is_uuid(cursor.split("~", 1)[1])
    assert sorted(seen) == sorted(created)
    client.post(f"/api/v1/sources/{created[0]}/archive", json={"expected_version": 1})
    archived = client.get(f"/api/v1/projects/{project['id']}/sources", params={"status": "archived"}).json()
    assert [item["id"] for item in archived["sources"]] == [created[0]]
    assert client.get(f"/api/v1/projects/{project['id']}/sources", params={"cursor": "junk"}).status_code == 422


def test_responses_never_expose_internal_ids(client):
    source, snapshot = _source(client)
    connection = _db(client)
    try:
        source_row, project_row = connection.execute(
            "SELECT s.id, s.project_id FROM sources s").fetchone()
        snapshot_row = connection.execute("SELECT id FROM source_snapshots").fetchone()[0]
    finally:
        connection.close()
    for url in (f"/api/v1/sources/{source['id']}", f"/api/v1/sources/{source['id']}/snapshots",
                f"/api/v1/snapshots/{snapshot['id']}", f"/api/v1/snapshots/{snapshot['id']}/integrity"):
        body = client.get(url).json()
        text = str(body)
        assert f"'id': {source_row}" not in text and f"'id': {snapshot_row}" not in text
        assert project_row not in text  # the internal project key never appears
    assert client.get(f"/api/v1/sources/{uuid.uuid4()}").status_code == 404
    assert client.get(f"/api/v1/snapshots/{uuid.uuid4()}").status_code == 404
    assert client.get("/api/v1/sources/1").status_code == 422  # internal integer IDs are not addressable


def test_research_routes_require_the_token(client):
    anonymous = TestClient(client.app, base_url=BASE)
    project = _project(client)
    assert anonymous.post(f"/api/v1/projects/{project['id']}/sources", json=_body()).status_code == 401
    assert anonymous.get(f"/api/v1/snapshots/{uuid.uuid4()}").status_code == 401
    assert _counts(client) == (0, 0)


def test_openapi_schemas_are_strict(client):
    schemas = client.app.openapi()["components"]["schemas"]
    for name in ("SourceAdmitIn", "SnapshotIn", "SnapshotCaptureIn", "SourceVersionIn"):
        assert schemas[name].get("additionalProperties") is False, name
    assert "sha256" not in schemas["SnapshotIn"]["properties"]
    assert "sha256" not in schemas["SnapshotCaptureIn"]["properties"]
