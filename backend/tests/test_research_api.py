"""M3.0-B research backend end to end: sources and file-backed snapshots, packages, claims and evidence, content
plans, version/hash-bound approvals and stale invalidation. No AI provider and no network are used."""

from __future__ import annotations

import base64
import hashlib
import sqlite3
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.research.packages import PackageService
from app.research.sources import SnapshotInput, SourceInput, SourceService

BASE = "http://127.0.0.1:8765"
TEXT = "Rockstar confirmed alligators in Leonida — 🐊\r\nSecond line   \nend"
PDF = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
RESEARCH_TABLES = ("sources", "source_snapshots", "research_packages", "research_package_versions", "claims",
                   "claim_evidence", "content_plans", "content_plan_versions", "approvals")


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


def _counts(client) -> dict[str, int]:
    connection = _db(client)
    try:
        return {table: connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in RESEARCH_TABLES}
    finally:
        connection.close()


def _artifacts(client) -> list[Path]:
    root = client.app.state.layout.root / "projects"
    return sorted(path for path in root.rglob("*") if path.is_file()) if root.exists() else []


def _project(client, name: str = "Vice City research") -> str:
    response = client.post("/api/v1/projects", json={"name": name})
    assert response.status_code == 201
    return response.json()["id"]


def _admit(client, project_id: str, *, snapshot: dict | None = None, **fields):
    body = {"kind": "url", "title": "Newswire: Trailer 2",
            "url": "https://www.rockstargames.com/newswire/article/example", "source_category": "official",
            "rights_status": "public_reference",
            "snapshot": {"content_type": "text/plain", "text": TEXT, **(snapshot or {})}, **fields}
    return client.post(f"/api/v1/projects/{project_id}/sources", json=body)


def _source(client, project_id: str, **kwargs) -> tuple[dict, dict]:
    response = _admit(client, project_id, **kwargs)
    assert response.status_code == 201, response.text
    return response.json()["source"], response.json()["snapshot"]


def _package_version(client, project_id: str, snapshot_id: str, *, claims: list | None = None,
                     package_id: str | None = None) -> dict:
    if package_id is None:
        package_id = client.post(f"/api/v1/projects/{project_id}/research-packages",
                                 json={"title": "Wildlife"}).json()["id"]
    if claims is None:
        claims = [{"statement": "Trailer 2 shows alligators", "criticality": "high", "disposition": "supported",
                   "evidence": [{"snapshot_id": snapshot_id, "relation": "supports", "locator_type": "text_quote",
                                 "locator": "alligators in Leonida"}]}]
    response = client.post(f"/api/v1/research-packages/{package_id}/versions",
                           json={"topic": "What Trailer 2 confirms", "summary": "Short summary", "claims": claims})
    assert response.status_code == 201, response.text
    return response.json()


def _approve(client, kind: str, version: dict, *, sha: str | None = None):
    return client.post(f"/api/v1/{kind}/{version['id']}/approve",
                       json={"expected_sha256": sha or version["content_sha256"]})


# --------------------------------------------------------------------------- sources and snapshots

def test_text_admission_stores_a_private_create_only_artifact_with_backend_hash(client):
    project = _project(client)
    source, snapshot = _source(client, project, publisher="Rockstar Games",
                               snapshot={"retrieved_at": "2026-11-20T10:00:00+01:00", "capture_note": "saved"})
    data = TEXT.encode("utf-8")
    assert source["project_id"] == project and source["origin_policy"] == "manual" and source["author"] is None
    assert snapshot["sha256"] == hashlib.sha256(data).hexdigest() and snapshot["size_bytes"] == len(data)
    assert snapshot["capture_method"] == "manual_text" and snapshot["is_latest"] is True
    assert snapshot["retrieved_at"].startswith("2026-11-20T09:00:00")
    assert "artifact_path" not in snapshot and "path" not in str(snapshot)  # no filesystem paths in the API
    (artifact,) = _artifacts(client)
    assert artifact.read_bytes() == data
    assert artifact.relative_to(client.app.state.layout.root).as_posix() == (
        f"projects/{project}/research/sources/{source['id']}/snapshots/{snapshot['id']}.txt")
    content = client.get(f"/api/v1/snapshots/{snapshot['id']}/content").json()
    assert content == {"snapshot": snapshot, "encoding": "utf-8", "content": TEXT}


@pytest.mark.parametrize(("content_type", "data", "suffix"), [
    ("application/pdf", PDF, ".pdf"), ("image/png", PNG, ".png"), ("image/jpeg", b"\xff\xd8\xff\xe0" + b"\x00" * 8, ".jpg"),
])
def test_file_admission_checks_magic_bytes_and_round_trips_as_base64(client, content_type, data, suffix):
    project = _project(client)
    source, snapshot = _source(client, project, kind="file", url=None, title="Press kit",
                               snapshot={"content_type": content_type, "text": None,
                                         "content_base64": base64.b64encode(data).decode(), "original_filename": "kit"})
    assert snapshot["capture_method"] == "manual_file" and snapshot["sha256"] == hashlib.sha256(data).hexdigest()
    assert _artifacts(client)[0].suffix == suffix
    content = client.get(f"/api/v1/snapshots/{snapshot['id']}/content").json()
    assert content["encoding"] == "base64" and base64.b64decode(content["content"]) == data


@pytest.mark.parametrize("snapshot", [
    {"content_type": "application/pdf", "text": None, "content_base64": base64.b64encode(PNG).decode()},
    {"content_type": "image/png", "text": None, "content_base64": base64.b64encode(b"<html>").decode()},
    {"content_type": "application/pdf", "text": "not base64"},
    {"content_type": "text/plain", "text": None, "content_base64": base64.b64encode(b"hi").decode()},
    {"content_type": "text/plain", "text": "a", "content_base64": "YQ=="},
    {"content_type": "application/json", "text": "{not json"},
    {"content_type": "text/plain", "text": "nul\x00inside"},
    {"content_type": "image/gif", "text": None, "content_base64": "R0lGODlh"},
    {"content_type": "application/pdf", "text": None, "content_base64": "%%%notbase64%%%"},
    {"content_type": "text/plain", "text": "x", "original_filename": "../../etc/passwd"},
    {"content_type": "text/plain", "text": "x", "original_filename": "C:\\Windows\\win.ini"},
    {"content_type": "text/plain", "text": "x", "original_filename": "CON.txt"},
    {"content_type": "text/plain", "text": "x", "artifact_path": "projects/x"},
    {"content_type": "text/plain", "text": "x", "sha256": "0" * 64},
], ids=["pdf-is-png", "png-is-html", "pdf-as-text", "text-as-base64", "both", "bad-json", "nul", "gif",
        "bad-base64", "traversal-name", "windows-path-name", "reserved-name", "caller-path", "caller-hash"])
def test_invalid_mime_content_and_path_inputs_leave_no_rows_or_files(client, snapshot):
    project = _project(client)
    assert _admit(client, project, snapshot=snapshot).status_code == 422
    assert _counts(client)["sources"] == 0 and _artifacts(client) == []


def test_size_limits_for_text_and_files(client):
    project = _project(client)
    assert _admit(client, project, snapshot={"text": "é" * 500_001}).status_code == 422  # 1,000,002 bytes
    too_big = base64.b64encode(PDF + b"0" * 10_000_000).decode()
    assert _admit(client, project, kind="file", url=None,
                  snapshot={"content_type": "application/pdf", "text": None, "content_base64": too_big}).status_code == 422
    assert _counts(client)["sources"] == 0 and _artifacts(client) == []


@pytest.mark.parametrize("fields", [
    {"url": "ftp://x.example/a"}, {"url": "javascript:alert(1)"}, {"url": "http://user:pw@x.example"},
    {"url": "HTTPS://x.example"}, {"url": None}, {"rights_status": "free"}, {"kind": "feed"},
    {"url": "https://x.example/?token=abcdef123456"}, {"title": "api_key=sk-or-v1-0123456789abcdef0123"},
], ids=["ftp", "javascript", "userinfo", "upper", "url-kind-without-url", "rights", "kind", "secret-url", "secret-title"])
def test_invalid_source_metadata_is_refused(client, fields):
    project = _project(client)
    response = _admit(client, project, **fields)
    assert response.status_code == 422
    assert "sk-or-v1" not in response.text and "abcdef123456" not in response.text
    assert _counts(client)["sources"] == 0


def test_capture_appends_versions_marks_latest_and_keeps_earlier_files(client):
    project = _project(client)
    source, first = _source(client, project)
    second = client.post(f"/api/v1/sources/{source['id']}/snapshots",
                         json={"content_type": "text/markdown", "text": "# updated"}).json()
    assert second["version"] == 2 and second["is_latest"] is True
    assert client.get(f"/api/v1/snapshots/{first['id']}").json()["is_latest"] is False
    assert client.get(f"/api/v1/snapshots/{first['id']}/content").json()["content"] == TEXT
    assert len(_artifacts(client)) == 2
    listed = client.get(f"/api/v1/sources/{source['id']}/snapshots").json()["snapshots"]
    assert [item["version"] for item in listed] == [1, 2]


def test_integrity_detects_tampered_and_missing_files_without_repair(client):
    project = _project(client)
    _, snapshot = _source(client, project)
    (artifact,) = _artifacts(client)
    assert client.get(f"/api/v1/snapshots/{snapshot['id']}/integrity").json()["status"] == "verified"
    artifact.write_bytes(b"tampered")
    report = client.get(f"/api/v1/snapshots/{snapshot['id']}/integrity").json()
    assert report["status"] == "mismatch" and report["computed_sha256"] == hashlib.sha256(b"tampered").hexdigest()
    assert client.get(f"/api/v1/snapshots/{snapshot['id']}/content").status_code == 409
    artifact.unlink()
    report = client.get(f"/api/v1/snapshots/{snapshot['id']}/integrity").json()
    assert report["status"] == "missing" and report["computed_sha256"] is None
    assert client.get(f"/api/v1/snapshots/{snapshot['id']}").json()["sha256"] == snapshot["sha256"]


def test_admission_is_atomic_when_the_database_fails_after_the_file_was_written(client, monkeypatch):
    project = _project(client)
    real_store = SourceService._store

    def store_then_fail(self, *args, **kwargs):
        real_store(self, *args, **kwargs)
        raise RuntimeError("simulated failure after the artifact was written")

    monkeypatch.setattr(SourceService, "_store", store_then_fail)
    with pytest.raises(RuntimeError, match="simulated failure"):
        SourceService(client.app.state.database, client.app.state.layout).admit(
            project, SourceInput(kind="text", title="t", source_category="official", rights_status="unknown"),
            SnapshotInput(content_type="text/plain", text="x"))
    assert _counts(client)["sources"] == 0 and _counts(client)["source_snapshots"] == 0
    assert _artifacts(client) == []  # the uncommitted file was removed


def test_create_only_writer_never_overwrites(tmp_path):
    from app.runtime.atomic import atomic_create_bytes

    target = tmp_path / "a" / "snapshot.txt"
    atomic_create_bytes(target, b"original")
    with pytest.raises(FileExistsError):
        atomic_create_bytes(target, b"replacement")
    assert target.read_bytes() == b"original"
    assert [path.name for path in target.parent.iterdir()] == ["snapshot.txt"]  # no stage left behind


def test_a_capture_whose_file_already_exists_fails_and_leaves_the_file_untouched(client):
    project = _project(client)
    source, _first = _source(client, project)
    colliding = str(uuid.uuid4())
    squatter = client.app.state.layout.resolve_inside(
        f"projects/{project}/research/sources/{source['id']}/snapshots/{colliding}.txt")
    squatter.write_bytes(b"pre-existing bytes")
    service = SourceService(client.app.state.database, client.app.state.layout, id_factory=lambda: colliding)
    with pytest.raises(FileExistsError):
        service.capture(source["id"], SnapshotInput(content_type="text/plain", text="overwrite attempt"))
    assert squatter.read_bytes() == b"pre-existing bytes"
    assert _counts(client)["source_snapshots"] == 1  # the capture row was rolled back


def test_idempotency_and_same_url_policy(client):
    project = _project(client)
    first = _admit(client, project, idempotency_key="admit-0001")
    replay = _admit(client, project, idempotency_key="admit-0001")
    assert (first.status_code, replay.status_code) == (201, 200) and first.json() == replay.json()
    assert _admit(client, project, idempotency_key="admit-0001", title="Other").status_code == 409
    assert _admit(client, project).json()["source"]["id"] != first.json()["source"]["id"]  # same URL, new source
    assert _counts(client)["sources"] == 2 and len(_artifacts(client)) == 2


def test_archive_lifecycle_blocks_captures_but_keeps_snapshots(client):
    project = _project(client)
    source, snapshot = _source(client, project)
    archived = client.post(f"/api/v1/sources/{source['id']}/archive", json={"expected_version": 1}).json()
    assert archived["status"] == "archived"
    assert client.post(f"/api/v1/sources/{source['id']}/snapshots",
                       json={"content_type": "text/plain", "text": "x"}).status_code == 409
    assert client.get(f"/api/v1/snapshots/{snapshot['id']}/integrity").json()["status"] == "verified"
    assert client.post(f"/api/v1/sources/{source['id']}/unarchive", json={"expected_version": 1}).status_code == 409
    client.post(f"/api/v1/projects/{project}/archive", json={"expected_version": 1})
    assert _admit(client, project).status_code == 409


# --------------------------------------------------------------------------- packages, claims and evidence

def test_package_version_links_claims_to_exact_snapshot_hashes_and_locators(client):
    project = _project(client)
    source, snapshot = _source(client, project)
    claims = [
        {"statement": "Alligators appear", "criticality": "high", "disposition": "supported",
         "evidence": [{"snapshot_id": snapshot["id"], "relation": "supports", "locator_type": "text_quote",
                       "locator": "alligators in Leonida"},
                      {"snapshot_id": snapshot["id"], "relation": "context", "locator_type": "char_range",
                       "locator": "0:8"}]},
        {"statement": "Release window", "criticality": "low", "disposition": "opinion", "evidence": []},
    ]
    version = _package_version(client, project, snapshot["id"], claims=claims)
    assert version["version"] == 1 and version["claim_count"] == 2 and version["review"]["state"] == "draft"
    first = version["claims"][0]
    assert [item["locator_type"] for item in first["evidence"]] == ["text_quote", "char_range"]
    quote, char_range = first["evidence"]
    assert quote["snapshot_sha256"] == snapshot["sha256"] and quote["source_id"] == source["id"]
    assert quote["excerpt_sha256"] == hashlib.sha256("alligators in Leonida".encode()).hexdigest()
    assert char_range["excerpt_sha256"] == hashlib.sha256(TEXT[0:8].encode()).hexdigest()
    claim = client.get(f"/api/v1/claims/{first['id']}").json()
    assert claim["package_version_id"] == version["id"] and claim["evidence"] == first["evidence"]

    expected = hashlib.sha256(__import__("json").dumps({
        "kind": "research_package_version", "package_id": version["package_id"], "version": 1,
        "topic": "What Trailer 2 confirms", "summary": "Short summary",
        "claims": [{"ordinal": i + 1, "statement": c["statement"], "criticality": c["criticality"],
                    "disposition": c["disposition"],
                    "evidence": [{"snapshot_id": e["snapshot_id"], "snapshot_sha256": e["snapshot_sha256"],
                                  "relation": e["relation"], "locator_type": e["locator_type"], "locator": e["locator"],
                                  "excerpt_sha256": e["excerpt_sha256"]} for e in c["evidence"]]}
                   for i, c in enumerate(version["claims"])],
    }, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    assert version["content_sha256"] == expected


@pytest.mark.parametrize(("evidence", "disposition"), [
    ({"relation": "supports", "locator_type": "text_quote", "locator": "not in the text"}, "supported"),
    ({"relation": "supports", "locator_type": "char_range", "locator": "5:9999"}, "supported"),
    ({"relation": "supports", "locator_type": "char_range", "locator": "abc"}, "supported"),
    ({"relation": "supports", "locator_type": "page", "locator": "1"}, "supported"),
    ({"relation": "context", "locator_type": "section", "locator": "Intro"}, "supported"),
    ({"relation": "supports", "locator_type": "section", "locator": "Intro"}, "contradicted"),
], ids=["quote-missing", "range-outside", "range-malformed", "page-on-text", "supported-without-support",
        "contradicted-without-contradiction"])
def test_invalid_evidence_is_refused_atomically(client, evidence, disposition):
    project = _project(client)
    _, snapshot = _source(client, project)
    package = client.post(f"/api/v1/projects/{project}/research-packages", json={"title": "P"}).json()
    response = client.post(f"/api/v1/research-packages/{package['id']}/versions", json={
        "topic": "t", "claims": [{"statement": "s", "criticality": "low", "disposition": disposition,
                                  "evidence": [{"snapshot_id": snapshot["id"], **evidence}]}]})
    assert response.status_code == 422
    counts = _counts(client)
    assert counts["research_package_versions"] == counts["claims"] == counts["claim_evidence"] == 0


def test_evidence_must_come_from_the_same_project_and_verify(client):
    project, other = _project(client), _project(client, "Other")
    _, foreign = _source(client, other)
    _, local = _source(client, project)
    package = client.post(f"/api/v1/projects/{project}/research-packages", json={"title": "P"}).json()
    body = lambda snapshot_id: {"topic": "t", "claims": [{"statement": "s", "criticality": "low", "disposition": "unresolved",
                                                          "evidence": [{"snapshot_id": snapshot_id, "relation": "context",
                                                                        "locator_type": "section", "locator": "x"}]}]}
    assert client.post(f"/api/v1/research-packages/{package['id']}/versions", json=body(foreign["id"])).status_code == 422
    assert client.post(f"/api/v1/research-packages/{package['id']}/versions", json=body(str(uuid.uuid4()))).status_code == 422
    for artifact in _artifacts(client):
        if local["id"] in artifact.name:
            artifact.write_bytes(b"corrupt")
    assert client.post(f"/api/v1/research-packages/{package['id']}/versions", json=body(local["id"])).status_code == 409
    assert _counts(client)["research_package_versions"] == 0


def test_a_failure_while_writing_claims_rolls_the_version_back(client, monkeypatch):
    project = _project(client)
    _, snapshot = _source(client, project)
    package = client.post(f"/api/v1/projects/{project}/research-packages", json={"title": "P"}).json()
    real_full = PackageService._full

    def fail(self, *args, **kwargs):
        raise RuntimeError("simulated failure after the claims were inserted")

    monkeypatch.setattr(PackageService, "_full", fail)
    with pytest.raises(RuntimeError):
        _package_version(client, project, snapshot["id"], package_id=package["id"])
    monkeypatch.setattr(PackageService, "_full", real_full)
    counts = _counts(client)
    assert counts["research_package_versions"] == counts["claims"] == counts["claim_evidence"] == 0


# --------------------------------------------------------------------------- approvals and stale state

def test_approval_is_bound_to_the_exact_hash_and_append_only(client):
    project = _project(client)
    _, snapshot = _source(client, project)
    version = _package_version(client, project, snapshot["id"])
    assert _approve(client, "research-package-versions", version, sha="0" * 64).status_code == 409
    approved = _approve(client, "research-package-versions", version).json()
    assert approved["review"]["state"] == "approved"
    assert approved["approvals"][0]["target_sha256"] == version["content_sha256"]
    assert approved["approvals"][0]["reviewer"] == "local_user"
    rejected = client.post(f"/api/v1/research-package-versions/{version['id']}/reject",
                           json={"expected_sha256": version["content_sha256"], "note": "changed my mind"}).json()
    assert rejected["review"]["state"] == "rejected" and [a["decision"] for a in rejected["approvals"]] == ["approved", "rejected"]


def test_unresolved_critical_claims_block_approval(client):
    project = _project(client)
    _, snapshot = _source(client, project)
    version = _package_version(client, project, snapshot["id"], claims=[
        {"statement": "Critical unknown", "criticality": "critical", "disposition": "unresolved", "evidence": []}])
    assert version["unresolved_critical_count"] == 1
    response = _approve(client, "research-package-versions", version)
    assert response.status_code == 409 and "critical" in response.text


def test_new_snapshot_makes_package_and_plan_stale_and_blocks_downstream(client):
    project = _project(client)
    source, snapshot = _source(client, project)
    package_version = _package_version(client, project, snapshot["id"])

    plan = client.post(f"/api/v1/projects/{project}/content-plans", json={"title": "Short #1"}).json()
    plan_body = {"research_package_version_id": package_version["id"], "format": "short", "angle": "Wildlife",
                 "outline": "1. Hook\n2. Evidence"}
    assert client.post(f"/api/v1/content-plans/{plan['id']}/versions", json=plan_body).status_code == 409  # unapproved
    _approve(client, "research-package-versions", package_version)
    plan_version = client.post(f"/api/v1/content-plans/{plan['id']}/versions", json=plan_body).json()
    assert plan_version["review"]["state"] == "draft"
    assert _approve(client, "content-plan-versions", plan_version).json()["review"]["state"] == "approved"

    client.post(f"/api/v1/sources/{source['id']}/snapshots", json={"content_type": "text/plain", "text": "new capture"})

    package_now = client.get(f"/api/v1/research-package-versions/{package_version['id']}").json()
    assert package_now["review"]["state"] == "stale"
    assert any("superseded" in reason for reason in package_now["review"]["stale_reasons"])
    assert package_now["claims"][0]["evidence"][0]["snapshot_is_latest"] is False
    plan_now = client.get(f"/api/v1/content-plan-versions/{plan_version['id']}").json()
    assert plan_now["review"]["state"] == "stale"
    assert any("no longer approved" in reason for reason in plan_now["review"]["stale_reasons"])
    assert _approve(client, "research-package-versions", package_now).status_code == 409
    assert _approve(client, "content-plan-versions", plan_now).status_code == 409
    assert client.post(f"/api/v1/content-plans/{plan['id']}/versions", json=plan_body).status_code == 409
    assert [a["decision"] for a in plan_now["approvals"]] == ["approved"]  # the record is kept, not erased


def test_a_newer_package_version_supersedes_the_approved_one(client):
    project = _project(client)
    _, snapshot = _source(client, project)
    first = _package_version(client, project, snapshot["id"])
    _approve(client, "research-package-versions", first)
    second = _package_version(client, project, snapshot["id"], package_id=first["package_id"])
    assert second["version"] == 2 and second["content_sha256"] != first["content_sha256"]
    old = client.get(f"/api/v1/research-package-versions/{first['id']}").json()
    assert old["review"] == {**old["review"], "state": "stale", "is_latest": False}
    assert _approve(client, "research-package-versions", old).status_code == 409
    detail = client.get(f"/api/v1/research-packages/{first['package_id']}").json()
    assert detail["version_count"] == 2 and detail["latest_version_id"] == second["id"]
    listed = client.get(f"/api/v1/research-packages/{first['package_id']}/versions", params={"limit": 1}).json()
    assert [v["version"] for v in listed["versions"]] == [2] and listed["next_cursor"] == "2"


def test_archived_project_blocks_new_packages_plans_versions_and_decisions(client):
    project = _project(client)
    _, snapshot = _source(client, project)
    version = _package_version(client, project, snapshot["id"])
    client.post(f"/api/v1/projects/{project}/archive", json={"expected_version": 1})
    assert client.post(f"/api/v1/projects/{project}/research-packages", json={"title": "x"}).status_code == 409
    assert client.post(f"/api/v1/projects/{project}/content-plans", json={"title": "x"}).status_code == 409
    assert _approve(client, "research-package-versions", version).status_code == 409
    assert client.get(f"/api/v1/research-package-versions/{version['id']}").status_code == 200


# --------------------------------------------------------------------------- immutability, IDs, security

def test_database_triggers_make_research_records_immutable(client):
    project = _project(client)
    source, snapshot = _source(client, project)
    version = _package_version(client, project, snapshot["id"])
    _approve(client, "research-package-versions", version)
    connection = _db(client)
    try:
        for table in ("source_snapshots", "research_package_versions", "claims", "claim_evidence", "approvals",
                      "research_packages"):
            with pytest.raises(sqlite3.IntegrityError, match="immutable"):
                connection.execute(f"UPDATE {table} SET public_id = public_id")
            with pytest.raises(sqlite3.IntegrityError, match="immutable"):
                connection.execute(f"DELETE FROM {table}")
        with pytest.raises(sqlite3.IntegrityError, match="cannot be deleted"):
            connection.execute("DELETE FROM sources")
        with pytest.raises(sqlite3.IntegrityError, match="provenance is immutable"):
            connection.execute("UPDATE sources SET rights_status = 'licensed'")
        connection.rollback()
    finally:
        connection.close()


def test_no_update_or_delete_routes_exist(client):
    paths = client.app.openapi()["paths"]
    research = {p: ops for p, ops in paths.items()
                if any(x in p for x in ("source", "snapshot", "research", "claim", "content-plan"))}
    assert len(research) >= 20
    assert not any(method in ops for ops in research.values() for method in ("put", "patch", "delete"))


def test_public_uuids_only_and_strict_schemas(client):
    project = _project(client)
    source, snapshot = _source(client, project)
    version = _package_version(client, project, snapshot["id"])
    connection = _db(client)
    try:
        internal_project = connection.execute("SELECT project_id FROM sources").fetchone()[0]
    finally:
        connection.close()
    for url in (f"/api/v1/sources/{source['id']}", f"/api/v1/research-package-versions/{version['id']}",
                f"/api/v1/projects/{project}/sources", f"/api/v1/projects/{project}/research-packages"):
        text = client.get(url).text
        assert internal_project not in text and "artifact_path" not in text and "projects/" not in text
    assert client.get("/api/v1/sources/1").status_code == 422
    assert client.post(f"/api/v1/projects/{project}/research-packages", json={"title": "x", "id": "chosen"}).status_code == 422
    schemas = client.app.openapi()["components"]["schemas"]
    for name in ("SourceAdmitIn", "SnapshotIn", "PackageVersionIn", "ClaimIn", "EvidenceIn", "PlanVersionIn", "DecisionIn"):
        assert schemas[name].get("additionalProperties") is False, name


def test_validation_errors_never_echo_content_and_routes_require_the_token(client):
    project = _project(client)
    marker = "MARKER-" + "q" * 30
    response = _admit(client, project, snapshot={"content_type": "image/gif", "text": marker})
    assert response.status_code == 422 and marker not in response.text
    anonymous = TestClient(client.app, base_url=BASE)
    assert anonymous.get(f"/api/v1/projects/{project}/research-packages").status_code == 401


def test_nothing_is_fetched_even_for_url_sources(client, monkeypatch):
    import socket

    def no_network(*_args, **_kwargs):
        raise AssertionError("M3.0 must not open network connections")

    monkeypatch.setattr(socket, "create_connection", no_network)
    from app.research.sources import FEED_ALLOWLIST
    assert FEED_ALLOWLIST == frozenset()
    project = _project(client)
    assert _admit(client, project).status_code == 201
