"""M3.1-A API: cloud processing, workflow runs, authorization and stage-start gates, read-only GETs, public UUIDs
only, the request-body size limit and locator verification status. No provider, network or credential is used."""

from __future__ import annotations

import base64
import json
import re
import sqlite3
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from app.config import Settings
from app.main import create_app
from app.workflows.cloud import ACKNOWLEDGEMENT_VERSION
from tests.workflows.helpers import MODEL_ID, T0, db_file_digest, insert_stage_run

BASE = "http://127.0.0.1:8765"
TEXT = "Rockstar confirmed alligators in Leonida."
PDF = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF\n"


def _client(settings, tmp_path):
    client = TestClient(create_app(settings, frontend_dist=tmp_path / "no-dist"), base_url=BASE)
    client.__enter__()
    client.headers["X-Studio-Token"] = client.get("/api/v1/session",
                                                  headers={"Sec-Fetch-Site": "same-origin"}).json()["token"]
    return client


@pytest.fixture
def client(settings, tmp_path):
    value = _client(settings, tmp_path)
    yield value
    value.__exit__(None, None, None)


@pytest.fixture
def enabled_client(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("STUDIO_ENABLE_AI_WORKFLOWS", "1")
    value = _client(Settings(), tmp_path)
    yield value
    value.__exit__(None, None, None)


def _project(client) -> dict:
    response = client.post("/api/v1/projects", json={"name": "Vice City"})
    assert response.status_code == 201
    return response.json()


def _source(client, project_id, **snapshot) -> dict:
    body = {"kind": "text", "title": "Newswire", "source_category": "official", "rights_status": "public_reference",
            "snapshot": {"content_type": "text/plain", "text": TEXT, **snapshot}}
    if snapshot.get("content_type") == "application/pdf":
        body["kind"] = "file"
    response = client.post(f"/api/v1/projects/{project_id}/sources", json=body)
    assert response.status_code == 201, response.text
    return response.json()["snapshot"]


def _run(client, project_id) -> dict:
    response = client.post(f"/api/v1/projects/{project_id}/workflow-runs", json={"topic": "Alligators",
                                                                                 "format": "short"})
    assert response.status_code == 201, response.text
    return response.json()


def _authorization_body(stage="research"):
    return {"stage": stage, "model": {"provider_id": "gemini", "model_id": MODEL_ID},
            "privacy_class": "cloud_acknowledged", "acknowledgement_version": ACKNOWLEDGEMENT_VERSION}


def _stage_body(snapshot_id, authorization_id=None):
    return {"authorization_id": authorization_id or str(uuid.uuid4()),
            "agent_spec": {"id": "research", "version": 1, "sha256": "c" * 64}, "snapshot_ids": [snapshot_id]}


def _enable(client, project):
    version = client.get(f"/api/v1/projects/{project['id']}").json()["version"]
    return client.post(f"/api/v1/projects/{project['id']}/cloud-processing/enable",
                       json={"expected_version": version, "acknowledgement_version": ACKNOWLEDGEMENT_VERSION})


def _add_model(client):
    connection = sqlite3.connect(client.app.state.database.path)
    stamp = "2026-11-22T12:00:00.000000Z"
    connection.execute("INSERT INTO ai_providers (id, enabled, config_json, created_at, updated_at) "
                       "VALUES ('gemini', 1, '{}', ?, ?)", (stamp, stamp))
    connection.execute("INSERT INTO ai_models (id, provider_id, provider_model_id, display_name, enabled, availability, "
                       "capabilities_json, metadata_source) VALUES (?, 'gemini', 'gemini-test', 'T', 1, 'available', "
                       "'[]', 'curated')", (MODEL_ID,))
    connection.commit()
    connection.close()


def _count(client, table) -> int:
    connection = sqlite3.connect(client.app.state.database.path)
    try:
        return connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    finally:
        connection.close()


# --------------------------------------------------------------------------- cloud processing

def test_acknowledgement_and_explicit_opt_in_and_out(client):
    ack = client.get("/api/v1/ai/cloud-processing-acknowledgement").json()
    assert ack["version"] == ACKNOWLEDGEMENT_VERSION and "cannot be recalled" in ack["text"]
    project = _project(client)
    assert (project["confidential"], project["cloud_opt_in_version"], project["cloud_opt_in_at"]) == (True, None, None)
    stale = client.post(f"/api/v1/projects/{project['id']}/cloud-processing/enable",
                        json={"expected_version": 1, "acknowledgement_version": "cloud-processing-v0"})
    assert stale.status_code == 409
    enabled = _enable(client, project)
    assert enabled.status_code == 200 and enabled.json()["confidential"] is False
    detail = client.get(f"/api/v1/projects/{project['id']}").json()
    assert detail["cloud_opt_in_version"] == ACKNOWLEDGEMENT_VERSION and detail["cloud_opt_in_at"] is not None
    disabled = client.post(f"/api/v1/projects/{project['id']}/cloud-processing/disable",
                           json={"expected_version": detail["version"]})
    assert disabled.status_code == 200
    body = disabled.json()
    assert body["project"]["confidential"] is True and body["revoked_authorization_ids"] == []
    assert body["already_dispatched"] == []


def test_t_conf_4_patch_cannot_change_confidentiality(client):
    project = _project(client)
    for field, value in (("confidential", False), ("cloud_opt_in_version", ACKNOWLEDGEMENT_VERSION)):
        response = client.patch(f"/api/v1/projects/{project['id']}", json={"expected_version": 1, field: value})
        assert response.status_code == 422
    assert client.get(f"/api/v1/projects/{project['id']}").json()["confidential"] is True


# --------------------------------------------------------------------------- flag gates

def test_authorization_and_stage_start_return_409_while_disabled(client):
    project = _project(client)
    snapshot = _source(client, project["id"])
    run = _run(client, project["id"])
    response = client.post(f"/api/v1/workflow-runs/{run['id']}/authorizations", json=_authorization_body())
    assert response.status_code == 409 and "disabled" in response.json()["detail"]
    for stage, body in (("research", _stage_body(snapshot["id"])),
                        ("strategy", {"authorization_id": str(uuid.uuid4()), "package_version_id": str(uuid.uuid4()),
                                      "agent_spec": {"id": "strategy", "version": 1, "sha256": "c" * 64}}),
                        ("script", {"authorization_id": str(uuid.uuid4()), "plan_version_id": str(uuid.uuid4()),
                                    "agent_spec": {"id": "script", "version": 1, "sha256": "c" * 64}}),
                        ("factcheck", {"authorization_id": str(uuid.uuid4()), "script_version_id": str(uuid.uuid4()),
                                       "agent_spec": {"id": "factcheck", "version": 1, "sha256": "c" * 64}})):
        response = client.post(f"/api/v1/workflow-runs/{run['id']}/stages/{stage}", json=body)
        assert response.status_code == 409 and "disabled" in response.json()["detail"], stage
    assert _count(client, "ai_run_authorizations") == 0 and _count(client, "jobs") == 0
    assert client.app.state.registry.get("ai.workflow.research") is None  # no workflow job type registered


def test_with_the_flag_on_stage_start_is_still_refused_without_handlers(enabled_client):
    client = enabled_client
    assert client.app.state.settings.enable_ai_workflows is True
    assert client.app.state.registry.get("ai.workflow.research") is None
    project = _project(client)
    snapshot = _source(client, project["id"])
    run = _run(client, project["id"])
    confidential = client.post(f"/api/v1/workflow-runs/{run['id']}/authorizations", json=_authorization_body())
    assert confidential.status_code == 409 and "confidential" in confidential.json()["detail"]
    assert _count(client, "ai_run_authorizations") == 0
    assert _enable(client, project).status_code == 200
    _add_model(client)
    created = client.post(f"/api/v1/workflow-runs/{run['id']}/authorizations", json=_authorization_body())
    assert created.status_code == 201, created.text
    authorization = created.json()["authorization"]
    assert authorization["status"] == "granted" and authorization["cost_status"] == "unknown"
    assert "does not prevent billing" in created.json()["disclosure"]
    start = client.post(f"/api/v1/workflow-runs/{run['id']}/stages/research",
                        json=_stage_body(snapshot["id"], authorization["id"]))
    assert start.status_code == 409 and "stage handler not available" in start.json()["detail"]
    assert _count(client, "jobs") == 0 and _count(client, "workflow_stage_runs") == 0


# --------------------------------------------------------------------------- reads

def test_runs_create_list_detail_and_stage_run_reads(client):
    project = _project(client)
    run = _run(client, project["id"])
    assert run["state"] == "draft" and run["next_allowed_stage"] == "research" and run["version"] == 1
    replay = client.post(f"/api/v1/projects/{project['id']}/workflow-runs",
                         json={"topic": "T2", "format": "long_form", "idempotency_key": "key-00001"})
    again = client.post(f"/api/v1/projects/{project['id']}/workflow-runs",
                        json={"topic": "T2", "format": "long_form", "idempotency_key": "key-00001"})
    assert replay.status_code == 201 and again.status_code == 200 and again.json()["id"] == replay.json()["id"]
    listed = client.get(f"/api/v1/projects/{project['id']}/workflow-runs?limit=1").json()
    assert len(listed["workflow_runs"]) == 1 and listed["next_cursor"]
    page2 = client.get(f"/api/v1/projects/{project['id']}/workflow-runs",
                       params={"limit": 1, "cursor": listed["next_cursor"]}).json()
    assert {listed["workflow_runs"][0]["id"], page2["workflow_runs"][0]["id"]} == {run["id"], replay.json()["id"]}
    stage_run_id, job_id, _ = insert_stage_run(_world_for(client), run["id"], job_status="failed",
                                               error_category="provider_error:timeout")
    detail = client.get(f"/api/v1/workflow-runs/{run['id']}").json()
    assert detail["state"] == "stage_failed" and detail["failed_stage"] == "research"
    assert detail["ledger"] == {"attempts": 0, "unknown_cost_attempts": 0, "totals": []}
    (stage,) = detail["stage_runs"]
    assert stage["id"] == stage_run_id and stage["status"] == "failed" and stage["job_id"] == job_id
    assert stage["provider_contact"] == "not_contacted" and stage["outputs"] == []
    assert client.get(f"/api/v1/workflow-stage-runs/{stage_run_id}").json() == stage
    abandon = client.post(f"/api/v1/workflow-runs/{run['id']}/abandon", json={"expected_version": 1})
    assert abandon.status_code == 200 and abandon.json()["state"] == "abandoned"
    for path in ("/api/v1/workflow-runs/", "/api/v1/workflow-stage-runs/", "/api/v1/snapshot-extractions/",
                 "/api/v1/scripts/", "/api/v1/script-versions/", "/api/v1/fact-check-reports/"):
        assert client.get(path + str(uuid.uuid4())).status_code == 404
        assert client.get(path + "1").status_code == 422  # internal integer keys are not accepted


def _world_for(client):
    from tests.workflows.helpers import Clock, World

    world = World(client.app.state.database, client.app.state.layout, Clock(T0))
    return world


class _WriteDetector:
    """T-RO-1: any write transaction or ORM flush during a GET fails the test."""

    def __init__(self, client, monkeypatch):
        database = client.app.state.database
        self.writes: list[str] = []

        def refuse_write():
            raise AssertionError("a GET opened a write transaction")

        monkeypatch.setattr(database, "write", refuse_write)
        self._engine = database._write
        self._listener = lambda *args: self.writes.append("BEGIN IMMEDIATE")
        event.listen(self._engine, "begin", self._listener)

    def close(self):
        event.remove(self._engine, "begin", self._listener)


def test_t_ro_1_every_workflow_get_is_read_only(client, monkeypatch):
    project = _project(client)
    snapshot = _source(client, project["id"])
    run = _run(client, project["id"])
    world = _world_for(client)
    stage_run_id, _job, _ = insert_stage_run(world, run["id"], job_status="running")
    # An expired authorization and a stage run whose job died: reads still succeed without writing.
    connection = sqlite3.connect(client.app.state.database.path)
    connection.execute("UPDATE jobs SET status = 'needs_verification', lease_owner = NULL, lease_expires_at = NULL")
    connection.commit()
    connection.close()
    before = db_file_digest(client.app.state.database.path)
    detector = _WriteDetector(client, monkeypatch)
    try:
        for path in ("/api/v1/ai/cloud-processing-acknowledgement", f"/api/v1/workflow-runs/{run['id']}",
                     f"/api/v1/projects/{project['id']}/workflow-runs", f"/api/v1/workflow-stage-runs/{stage_run_id}",
                     f"/api/v1/projects/{project['id']}", f"/api/v1/snapshots/{snapshot['id']}"):
            first = client.get(path)
            second = client.get(path)
            assert first.status_code == 200, (path, first.text)
            assert first.json() == second.json(), path
        assert detector.writes == []
    finally:
        detector.close()
    assert db_file_digest(client.app.state.database.path) == before
    assert client.get(f"/api/v1/workflow-runs/{run['id']}").json()["state"] == "stage_failed"


_INTERNAL = re.compile(r'"(?:project_id|run_id|stage_run_id|snapshot_id|authorization_id|id)":\s*(\d+)\b')


def test_responses_carry_public_uuids_only_and_no_paths(enabled_client):
    client = enabled_client
    project = _project(client)
    _enable(client, project)
    _add_model(client)
    run = _run(client, project["id"])
    authorization = client.post(f"/api/v1/workflow-runs/{run['id']}/authorizations",
                                json=_authorization_body()).json()
    stage_run_id, _job, internal_stage_run = insert_stage_run(_world_for(client), run["id"], job_status="succeeded")
    texts = [json.dumps(authorization), client.get(f"/api/v1/workflow-runs/{run['id']}").text,
             client.get(f"/api/v1/workflow-stage-runs/{stage_run_id}").text,
             client.get(f"/api/v1/projects/{project['id']}/workflow-runs").text]
    data_root = str(client.app.state.layout.root)
    for text in texts:
        assert not _INTERNAL.search(text), text
        assert "artifact_path" not in text and data_root not in text and "projects/" not in text
        assert "legacy" not in text
    detail = json.loads(texts[1])
    for value in (detail["id"], detail["project_id"], detail["research_package_id"],
                  detail["stage_runs"][0]["id"], detail["stage_runs"][0]["authorization"]["id"]):
        assert str(uuid.UUID(value)) == value
    assert str(internal_stage_run) not in {detail["stage_runs"][0]["id"]}


def test_extraction_read_route_reports_integrity_and_hides_paths(client):
    from app.workflows.extractions import ExtractionService

    project = _project(client)
    snapshot = _source(client, project["id"], content_type="text/html", text="<p>Tom &amp; Jerry</p>")
    service = ExtractionService(client.app.state.database, client.app.state.layout)
    record = service.record(snapshot["id"], extractor="html-text/1", data=b"Tom & Jerry", truncated=False)
    body = client.get(f"/api/v1/snapshot-extractions/{record.extraction.id}").json()
    assert body["integrity"] == {"status": "verified", "snapshot_binding": "matches", "derivation": "not_checked",
                                 "computed_sha256": record.extraction.sha256, "computed_size_bytes": 11}
    assert body["text"] == "Tom & Jerry" and "artifact_path" not in body and "projects/" not in json.dumps(body)


# --------------------------------------------------------------------------- evidence locators

def test_page_locators_are_reported_unverified_and_extract_quote_is_not_accepted_yet(client):
    project = _project(client)
    text_snapshot = _source(client, project["id"])
    pdf_snapshot = _source(client, project["id"], content_type="application/pdf", text=None,
                           content_base64=base64.b64encode(PDF).decode())
    package = client.post(f"/api/v1/projects/{project['id']}/research-packages", json={"title": "P"}).json()
    claims = [{"statement": "Alligators", "criticality": "low", "disposition": "supported", "evidence": [
        {"snapshot_id": text_snapshot["id"], "relation": "supports", "locator_type": "text_quote",
         "locator": "alligators in Leonida"},
        {"snapshot_id": pdf_snapshot["id"], "relation": "context", "locator_type": "page", "locator": "999"},
        {"snapshot_id": text_snapshot["id"], "relation": "context", "locator_type": "section", "locator": "Intro"}]}]
    response = client.post(f"/api/v1/research-packages/{package['id']}/versions",
                           json={"topic": "T", "claims": claims})
    assert response.status_code == 201, response.text
    evidence = response.json()["claims"][0]["evidence"]
    assert [(item["locator_type"], item["locator_verified"]) for item in evidence] == [
        ("text_quote", True), ("page", False), ("section", False)]
    assert all(item["extraction_id"] is None and item["extraction_sha256"] is None for item in evidence)
    extract = [{"statement": "x", "criticality": "low", "disposition": "unresolved", "evidence": [
        {"snapshot_id": text_snapshot["id"], "relation": "context", "locator_type": "extract_quote",
         "locator": "alligators"}]}]
    refused = client.post(f"/api/v1/research-packages/{package['id']}/versions", json={"topic": "T", "claims": extract})
    assert refused.status_code == 422


# --------------------------------------------------------------------------- request-body size limit

@pytest.fixture
def small_limit_client(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("STUDIO_MAX_REQUEST_BODY_BYTES", str(64 * 1024))
    value = _client(Settings(), tmp_path)
    yield value
    value.__exit__(None, None, None)


def test_declared_oversized_body_is_refused_before_parsing(small_limit_client):
    client = small_limit_client
    body = json.dumps({"name": "x" * (70 * 1024)}).encode()
    response = client.post("/api/v1/projects", content=body, headers={"Content-Type": "application/json"})
    assert response.status_code == 413 and "limit" in response.json()["detail"]
    assert _count(client, "projects") == 0


def test_chunked_oversized_body_is_counted_and_refused(small_limit_client):
    client = small_limit_client
    chunks = [b'{"name": "', *([b"x" * 8192] * 10), b'"}']

    def stream():
        yield from chunks

    response = client.post("/api/v1/projects", content=stream(), headers={"Content-Type": "application/json"})
    assert response.status_code == 413
    assert _count(client, "projects") == 0


def test_chunked_body_within_the_limit_is_delivered_whole(small_limit_client):
    client = small_limit_client
    chunks = [b'{"name": ', b'"Chunked', b' project"}']
    response = client.post("/api/v1/projects", content=iter(chunks), headers={"Content-Type": "application/json"})
    assert response.status_code == 201 and response.json()["name"] == "Chunked project"


@pytest.mark.parametrize("value", ["abc", "-1", "1.5"])
def test_invalid_content_length_is_refused(value):
    import asyncio

    from app.security.body_limit import BodySizeLimitMiddleware

    sent: list[dict] = []
    called: list[bool] = []

    async def app(scope, receive, send):  # pragma: no cover - must not be called
        called.append(True)

    async def receive():
        return {"type": "http.request", "body": b"{}", "more_body": False}

    async def send(message):
        sent.append(message)

    middleware = BodySizeLimitMiddleware(app, max_body_bytes=1024)
    scope = {"type": "http", "method": "POST", "path": "/api/v1/projects",
             "headers": [(b"content-length", value.encode())]}
    asyncio.run(middleware(scope, receive, send))
    assert sent[0]["status"] == 400 and not called


def test_body_that_exceeds_its_declared_length_is_still_counted():
    import asyncio

    from app.security.body_limit import BodySizeLimitMiddleware

    sent: list[dict] = []
    called: list[bool] = []
    messages = [{"type": "http.request", "body": b"x" * 600, "more_body": True},
                {"type": "http.request", "body": b"x" * 600, "more_body": False}]

    async def app(scope, receive, send):  # pragma: no cover - must not be called
        called.append(True)

    async def receive():
        return messages.pop(0)

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": "POST", "path": "/x", "headers": [(b"content-length", b"10")]}
    asyncio.run(BodySizeLimitMiddleware(app, max_body_bytes=1000)(scope, receive, send))
    assert sent[0]["status"] == 413 and not called


def test_default_limit_admits_the_largest_legitimate_snapshot(settings):
    assert settings.max_request_body_bytes == 16 * 1024 * 1024
    assert settings.enable_ai_workflows is False
    largest = len(base64.b64encode(b"\0" * 10_000_000)) + 4096
    assert largest < settings.max_request_body_bytes
