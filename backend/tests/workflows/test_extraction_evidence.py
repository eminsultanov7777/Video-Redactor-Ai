"""HTML extraction and extracted-evidence integration (M3.1 spec §10.2, §10.3): derivation, create-only persistence,
re-derivation verification, extract_quote evidence on the human route, canonical hashes, stale detection, and the
read-only extraction API. No provider, network or credential is used."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from app.main import create_app
from app.research.common import canonical_sha256
from app.workflows.extract_html import MAX_CHARACTERS, TRUNCATION_MARKER, extract_html_text
from app.workflows.extractions import ExtractionService, extraction_path
from tests.workflows.helpers import db_file_digest

BASE = "http://127.0.0.1:8765"
HTML = "<html><body><p>Tom &amp; Jerry   visit <b>Vice City</b>.</p><script>steal()</script><p>Second</p></body></html>"
EXTRACTED = "Tom & Jerry visit Vice City.\n\nSecond"
NOW = "2026-11-22T12:00:00.000000Z"


@pytest.fixture
def client(settings, tmp_path):
    with TestClient(create_app(settings, frontend_dist=tmp_path / "no-dist"), base_url=BASE) as value:
        value.headers["X-Studio-Token"] = value.get(
            "/api/v1/session", headers={"Sec-Fetch-Site": "same-origin"}).json()["token"]
        yield value


def _project(client) -> str:
    return client.post("/api/v1/projects", json={"name": "Vice City"}).json()["id"]


def _admit(client, project_id, text=HTML, content_type="text/html") -> tuple[dict, dict]:
    response = client.post(f"/api/v1/projects/{project_id}/sources", json={
        "kind": "text", "title": "Newswire", "source_category": "official", "rights_status": "public_reference",
        "snapshot": {"content_type": content_type, "text": text}})
    assert response.status_code == 201, response.text
    return response.json()["source"], response.json()["snapshot"]


def _service(client) -> ExtractionService:
    return ExtractionService(client.app.state.database, client.app.state.layout)


def _extraction_file(client, project_id, source_id, snapshot_id, extractor="html-text/1") -> Path:
    return client.app.state.layout.resolve_inside(extraction_path(project_id, source_id, snapshot_id, extractor))


def _raw_file(client, project_id, source_id, snapshot_id) -> Path:
    root = client.app.state.layout.root / "projects" / project_id / "research" / "sources" / source_id / "snapshots"
    (path,) = list(root.glob(f"{snapshot_id}.*"))
    return path


def _db(client) -> sqlite3.Connection:
    connection = sqlite3.connect(client.app.state.database.path)
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _count(client, table) -> int:
    connection = _db(client)
    try:
        return connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    finally:
        connection.close()


def _version(client, snapshot_id, extraction_id, *, locator="Tom & Jerry visit Vice City.", package_id=None,
             project_id=None, disposition="supported", locator_type="extract_quote"):
    if package_id is None:
        package_id = client.post(f"/api/v1/projects/{project_id}/research-packages", json={"title": "P"}).json()["id"]
    item = {"snapshot_id": snapshot_id, "relation": "supports", "locator_type": locator_type, "locator": locator}
    if extraction_id is not None:
        item["extraction_id"] = extraction_id
    claims = [{"statement": "Tom and Jerry visit Vice City", "criticality": "high", "disposition": disposition,
               "evidence": [item]}]
    return client.post(f"/api/v1/research-packages/{package_id}/versions",
                       json={"topic": "Visitors", "claims": claims}), package_id


def _setup(client):
    project = _project(client)
    source, snapshot = _admit(client, project)
    record = _service(client).extract(snapshot["id"])
    return project, source, snapshot, record.extraction


def _insert_extraction(client, snapshot_id, *, extractor="html-text/1", data=EXTRACTED.encode(), snapshot_sha256=None,
                       relative=None, truncated=0) -> str:
    """A record inserted directly (as a corrupted or forged database would hold it); never via the service."""
    connection = _db(client)
    try:
        snapshot_row, sha = connection.execute("SELECT id, sha256 FROM source_snapshots WHERE public_id = ?",
                                               (snapshot_id,)).fetchone()
        public_id = str(uuid.uuid4())
        relative = relative or f"projects/forged/{public_id}.txt"
        connection.execute(
            "INSERT INTO snapshot_extractions (public_id, snapshot_id, snapshot_sha256, extractor, artifact_path, "
            "sha256, size_bytes, truncated, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (public_id, snapshot_row, snapshot_sha256 or sha, extractor, relative, hashlib.sha256(data).hexdigest(),
             len(data), truncated, NOW))
        connection.commit()
    finally:
        connection.close()
    target = client.app.state.layout.resolve_inside(relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return public_id


# --------------------------------------------------------------------------- extraction and persistence

def test_html_extraction_is_derived_from_the_verified_raw_bytes_and_persisted(client):
    project, source, snapshot, extraction = _setup(client)
    expected = extract_html_text(HTML.encode())
    assert expected.text == EXTRACTED
    assert extraction.extractor == "html-text/1" and extraction.snapshot_sha256 == snapshot["sha256"]
    assert extraction.sha256 == expected.sha256 and extraction.size_bytes == expected.size_bytes
    assert extraction.truncated is False and extraction.snapshot_id == snapshot["id"]
    path = _extraction_file(client, project, source["id"], snapshot["id"])
    assert path.read_bytes() == expected.data and path.name == f"{snapshot['id']}.html-text-1.txt"


def test_truncation_flag_is_recorded(client):
    project = _project(client)
    _source, snapshot = _admit(client, project, text="<p>" + "a" * (MAX_CHARACTERS + 5) + "</p>")
    extraction = _service(client).extract(snapshot["id"]).extraction
    detail = _service(client).get(extraction.id)
    assert extraction.truncated is True and detail.text.endswith(TRUNCATION_MARKER)
    assert len(detail.text) == MAX_CHARACTERS and detail.integrity.derivation == "verified"


def test_extraction_is_reused_idempotently_and_never_rewritten(client):
    project, source, snapshot, extraction = _setup(client)
    path = _extraction_file(client, project, source["id"], snapshot["id"])
    stamp = path.stat().st_mtime_ns
    again = _service(client).extract(snapshot["id"])
    assert not again.created and again.extraction.id == extraction.id
    assert path.stat().st_mtime_ns == stamp and _count(client, "snapshot_extractions") == 1


def test_create_only_refuses_a_different_unrecorded_file(client):
    project = _project(client)
    source, snapshot = _admit(client, project)
    path = _extraction_file(client, project, source["id"], snapshot["id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"someone else's bytes")
    with pytest.raises(Exception, match="never overwritten"):
        _service(client).extract(snapshot["id"])
    assert path.read_bytes() == b"someone else's bytes" and _count(client, "snapshot_extractions") == 0
    path.write_bytes(EXTRACTED.encode())  # a byte-identical leftover of an uncommitted attempt is accepted
    assert _service(client).extract(snapshot["id"]).created


@pytest.mark.parametrize(("content_type", "text", "message"), [
    ("text/plain", "plain", "text/html"), ("text/markdown", "# md", "text/html")])
def test_only_html_snapshots_are_extracted(client, content_type, text, message):
    project = _project(client)
    _source, snapshot = _admit(client, project, text=text, content_type=content_type)
    with pytest.raises(Exception, match=message):
        _service(client).extract(snapshot["id"])


def test_a_corrupted_raw_snapshot_is_never_extracted(client):
    project = _project(client)
    source, snapshot = _admit(client, project)
    _raw_file(client, project, source["id"], snapshot["id"]).write_bytes(b"<p>changed</p>")
    with pytest.raises(Exception, match="integrity"):
        _service(client).extract(snapshot["id"])
    assert _count(client, "snapshot_extractions") == 0


def test_unknown_extractor_versions_are_refused(client):
    _project_id, _source, snapshot, _extraction = _setup(client)
    with pytest.raises(Exception, match="supported extractor"):
        _service(client).extract(snapshot["id"], extractor="html-text/9")


# --------------------------------------------------------------------------- verification

def test_get_reports_every_integrity_fact_and_serves_text_only_when_verified(client):
    project, source, snapshot, extraction = _setup(client)
    body = client.get(f"/api/v1/snapshot-extractions/{extraction.id}").json()
    assert body["integrity"] == {"status": "verified", "snapshot_binding": "matches", "raw_snapshot": "verified",
                                 "derivation": "verified", "computed_sha256": extraction.sha256,
                                 "computed_size_bytes": extraction.size_bytes}
    assert body["text"] == EXTRACTED and body["id"] == extraction.id and body["snapshot_id"] == snapshot["id"]
    text = json.dumps(body)
    assert "artifact_path" not in text and "projects/" not in text
    assert str(client.app.state.layout.root) not in text and '"id": 1' not in text


def test_tampered_and_missing_extraction_files(client):
    project, source, snapshot, extraction = _setup(client)
    path = _extraction_file(client, project, source["id"], snapshot["id"])
    path.write_bytes(b"tampered")
    body = client.get(f"/api/v1/snapshot-extractions/{extraction.id}").json()
    assert body["integrity"]["status"] == "mismatch" and body["text"] is None
    assert body["integrity"]["derivation"] == "verified"  # the record still derives; the file does not match it
    with pytest.raises(Exception, match="never replaced"):
        _service(client).extract(snapshot["id"])
    path.unlink()
    body = client.get(f"/api/v1/snapshot-extractions/{extraction.id}").json()
    assert body["integrity"]["status"] == "missing" and body["integrity"]["computed_sha256"] is None
    assert body["text"] is None


def test_a_corrupted_raw_snapshot_is_reported_and_derivation_is_not_checked(client):
    project, source, snapshot, extraction = _setup(client)
    _raw_file(client, project, source["id"], snapshot["id"]).write_bytes(b"<p>changed</p>")
    body = client.get(f"/api/v1/snapshot-extractions/{extraction.id}").json()
    assert body["integrity"]["raw_snapshot"] == "mismatch" and body["integrity"]["derivation"] == "not_checked"
    assert body["text"] is None


def test_wrong_snapshot_binding_and_forged_records_fail_verification(client):
    project = _project(client)
    _source, snapshot = _admit(client, project)
    binding = _insert_extraction(client, snapshot["id"], extractor="html-text/1", snapshot_sha256="0" * 64)
    body = client.get(f"/api/v1/snapshot-extractions/{binding}").json()
    assert body["integrity"]["snapshot_binding"] == "mismatch" and body["text"] is None
    forged = _insert_extraction(client, snapshot["id"], extractor="html-text/2",
                                data=b"Tom & Jerry visit Vice City. Forged addition.")
    body = client.get(f"/api/v1/snapshot-extractions/{forged}").json()
    assert body["integrity"]["status"] == "verified"  # self-consistent file ...
    assert body["integrity"]["derivation"] == "mismatch" and body["text"] is None  # ... but not a derivation


# --------------------------------------------------------------------------- extracted evidence

def test_extract_quote_evidence_is_verified_and_keeps_raw_provenance(client):
    project, source, snapshot, extraction = _setup(client)
    response, _package = _version(client, snapshot["id"], extraction.id, project_id=project)
    assert response.status_code == 201, response.text
    (item,) = response.json()["claims"][0]["evidence"]
    assert item["locator_type"] == "extract_quote" and item["locator"] == "Tom & Jerry visit Vice City."
    assert item["snapshot_id"] == snapshot["id"] and item["snapshot_sha256"] == snapshot["sha256"]
    assert item["extraction_id"] == extraction.id and item["extraction_sha256"] == extraction.sha256
    assert item["excerpt_sha256"] == hashlib.sha256(b"Tom & Jerry visit Vice City.").hexdigest()
    assert item["locator_verified"] is True
    assert response.json()["review"]["stale_reasons"] == []


def test_the_same_quote_as_raw_text_quote_is_still_refused(client):
    project, _source, snapshot, _extraction = _setup(client)
    response, _ = _version(client, snapshot["id"], None, project_id=project, locator_type="text_quote",
                           locator="Tom & Jerry")
    assert response.status_code == 422 and "does not occur" in response.text


@pytest.mark.parametrize("quote", ["Tom &  Jerry", "tom & jerry", "Tom &amp; Jerry", "steal()",
                                   "Tom & Jerry visit Vice City. ", "Jerry   visit"],
                         ids=["extra-space", "case", "raw-entity", "removed-script", "trailing-space",
                              "raw-whitespace"])
def test_near_miss_quotes_are_refused(client, quote):
    project, _source, snapshot, extraction = _setup(client)
    response, _ = _version(client, snapshot["id"], extraction.id, project_id=project, locator=quote)
    assert response.status_code == 422 and "exactly" in response.text
    assert _count(client, "claim_evidence") == 0


def test_credential_like_quotes_are_refused(client):
    # Admission already refuses credential-like snapshot text, so the quote check is the second line of defence.
    project, _source, snapshot, extraction = _setup(client)
    response, _ = _version(client, snapshot["id"], extraction.id, project_id=project,
                           locator="password=hunter2hunter2")
    assert response.status_code == 422 and "credential" in response.text and "hunter2" not in response.text
    assert _count(client, "claim_evidence") == 0


@pytest.mark.parametrize("problem", ["missing_id", "raw_with_id", "unknown", "other_snapshot"])
def test_extraction_references_are_required_and_must_match(client, problem):
    project, source, snapshot, extraction = _setup(client)
    other_source, other = _admit(client, project, text="<p>Tom &amp; Jerry visit Vice City.</p>")
    other_extraction = _service(client).extract(other["id"]).extraction
    kwargs = {"project_id": project}
    if problem == "missing_id":
        response, _ = _version(client, snapshot["id"], None, **kwargs)
    elif problem == "raw_with_id":
        response, _ = _version(client, snapshot["id"], extraction.id, locator_type="text_quote", locator="Vice",
                               **kwargs)
    elif problem == "unknown":
        response, _ = _version(client, snapshot["id"], str(uuid.uuid4()), **kwargs)
    else:
        response, _ = _version(client, snapshot["id"], other_extraction.id, **kwargs)
    assert response.status_code == 422, response.text
    assert _count(client, "claim_evidence") == 0


@pytest.mark.parametrize("corruption", ["tampered", "missing", "raw", "binding", "extractor", "forged"])
def test_corrupted_or_stale_extractions_are_refused_as_evidence(client, corruption):
    project, source, snapshot, extraction = _setup(client)
    extraction_id = extraction.id
    path = _extraction_file(client, project, source["id"], snapshot["id"])
    if corruption == "tampered":
        path.write_bytes(b"Tom & Jerry visit Vice City. and more")
    elif corruption == "missing":
        path.unlink()
    elif corruption == "raw":
        _raw_file(client, project, source["id"], snapshot["id"]).write_bytes(b"<p>Tom &amp; Jerry visit Vice City.</p>")
    elif corruption == "binding":
        extraction_id = _insert_extraction(client, snapshot["id"], extractor="html-text/3", snapshot_sha256="0" * 64)
    elif corruption == "extractor":
        extraction_id = _insert_extraction(client, snapshot["id"], extractor="html-text/9")
    else:
        extraction_id = _insert_extraction(client, snapshot["id"], extractor="html-text/2",
                                           data=(EXTRACTED + " Forged.").encode())
    response, _ = _version(client, snapshot["id"], extraction_id, project_id=project)
    assert response.status_code == 409, response.text
    assert _count(client, "claim_evidence") == 0


# --------------------------------------------------------------------------- canonical hashes

def test_raw_evidence_canonical_hash_is_byte_identical_to_m3_0_b(client):
    project = _project(client)
    _source, snapshot = _admit(client, project, text="Rockstar confirmed alligators.", content_type="text/plain")
    response, package_id = _version(client, snapshot["id"], None, project_id=project, locator_type="text_quote",
                                    locator="alligators")
    body = response.json()
    expected = canonical_sha256({
        "kind": "research_package_version", "package_id": package_id, "version": 1, "topic": "Visitors",
        "summary": None,
        "claims": [{"ordinal": 1, "statement": "Tom and Jerry visit Vice City", "criticality": "high",
                    "disposition": "supported",
                    "evidence": [{"snapshot_id": snapshot["id"], "snapshot_sha256": snapshot["sha256"],
                                  "relation": "supports", "locator_type": "text_quote", "locator": "alligators",
                                  "excerpt_sha256": hashlib.sha256(b"alligators").hexdigest()}]}]})
    assert body["content_sha256"] == expected


def test_extracted_evidence_adds_exactly_extractor_and_extraction_sha256(client):
    project, _source, snapshot, extraction = _setup(client)
    response, package_id = _version(client, snapshot["id"], extraction.id, project_id=project)
    body = response.json()
    quote = "Tom & Jerry visit Vice City."
    evidence = {"snapshot_id": snapshot["id"], "snapshot_sha256": snapshot["sha256"], "relation": "supports",
                "locator_type": "extract_quote", "locator": quote,
                "excerpt_sha256": hashlib.sha256(quote.encode()).hexdigest()}

    def canonical(item):
        return canonical_sha256({
            "kind": "research_package_version", "package_id": package_id, "version": 1, "topic": "Visitors",
            "summary": None, "claims": [{"ordinal": 1, "statement": "Tom and Jerry visit Vice City",
                                         "criticality": "high", "disposition": "supported", "evidence": [item]}]})

    with_keys = canonical({**evidence, "extractor": "html-text/1", "extraction_sha256": extraction.sha256})
    assert body["content_sha256"] == with_keys
    assert body["content_sha256"] != canonical(evidence)


# --------------------------------------------------------------------------- stale detection and approval

@pytest.mark.parametrize("corruption", ["tampered", "missing", "raw"])
def test_a_version_citing_a_failed_extraction_is_stale_and_cannot_be_approved(client, corruption):
    project, source, snapshot, extraction = _setup(client)
    response, _ = _version(client, snapshot["id"], extraction.id, project_id=project)
    version = response.json()
    approve = {"expected_sha256": version["content_sha256"]}
    path = _extraction_file(client, project, source["id"], snapshot["id"])
    if corruption == "tampered":
        path.write_bytes(b"tampered")
    elif corruption == "missing":
        path.unlink()
    else:
        _raw_file(client, project, source["id"], snapshot["id"]).write_bytes(b"<p>x</p>")
    current = client.get(f"/api/v1/research-package-versions/{version['id']}").json()
    assert current["review"]["state"] == "stale"
    assert f"extraction {extraction.id} failed integrity" in current["review"]["stale_reasons"]
    refused = client.post(f"/api/v1/research-package-versions/{version['id']}/approve", json=approve)
    assert refused.status_code == 409 and "failed integrity" in refused.json()["detail"]


def test_a_version_citing_a_valid_extraction_is_approvable_and_later_corruption_makes_it_stale(client):
    project, source, snapshot, extraction = _setup(client)
    version = _version(client, snapshot["id"], extraction.id, project_id=project)[0].json()
    approved = client.post(f"/api/v1/research-package-versions/{version['id']}/approve",
                           json={"expected_sha256": version["content_sha256"]})
    assert approved.status_code == 200 and approved.json()["review"]["state"] == "approved"
    _extraction_file(client, project, source["id"], snapshot["id"]).write_bytes(b"x")
    assert client.get(f"/api/v1/research-package-versions/{version['id']}").json()["review"]["state"] == "stale"


# --------------------------------------------------------------------------- read-only GETs

def test_extraction_and_evidence_gets_are_read_only(client, monkeypatch):
    project, source, snapshot, extraction = _setup(client)
    version = _version(client, snapshot["id"], extraction.id, project_id=project)[0].json()
    _extraction_file(client, project, source["id"], snapshot["id"]).write_bytes(b"tampered")  # stale reads too
    database = client.app.state.database
    before = db_file_digest(database.path)
    begins: list[str] = []

    def refuse():
        raise AssertionError("a GET opened a write transaction")

    monkeypatch.setattr(database, "write", refuse)
    listener = lambda *args: begins.append("BEGIN IMMEDIATE")  # noqa: E731
    event.listen(database._write, "begin", listener)
    try:
        for path in (f"/api/v1/snapshot-extractions/{extraction.id}",
                     f"/api/v1/research-package-versions/{version['id']}",
                     f"/api/v1/claims/{version['claims'][0]['id']}"):
            first, second = client.get(path), client.get(path)
            assert first.status_code == 200 and first.json() == second.json(), path
    finally:
        event.remove(database._write, "begin", listener)
    assert begins == [] and db_file_digest(database.path) == before
