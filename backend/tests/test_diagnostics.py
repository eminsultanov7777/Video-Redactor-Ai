from __future__ import annotations

import os
import subprocess
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.db.models import WorkerHeartbeat, utc_now
from app.main import build_openapi, create_app

BASE = "http://127.0.0.1:8765"


@pytest.fixture
def client(settings, tmp_path):
    with TestClient(create_app(settings, frontend_dist=tmp_path / "no-dist"), base_url=BASE) as value:
        token = value.get("/api/v1/session", headers={"Sec-Fetch-Site": "same-origin"}).json()["token"]
        value.headers["X-Studio-Token"] = token
        yield value


def _beat(client: TestClient, *, age_seconds: float, status: str = "running") -> None:
    now = utc_now()
    with client.app.state.database.write() as session:
        session.merge(WorkerHeartbeat(worker_id="w1", pid=123, status=status, version="0.1.0",
                                      started_at=now, last_seen_at=now - timedelta(seconds=age_seconds)))


def test_diagnostics_report_database_disk_tools_and_worker(client, settings):
    body = client.get("/api/v1/diagnostics").json()
    assert body["database"]["ok"] is True and body["database"]["revision"] == body["database"]["head"]
    assert body["disk"]["data_root"] == str(settings.data_root.resolve()) and body["disk"]["free_bytes"] > 0
    assert set(body["tools"]) == {"ffmpeg", "ffprobe"}
    assert body["disk"]["root_access_warnings"] == []
    assert body["disk"]["access_warnings"] == {}
    assert body["worker"]["online"] is False and body["worker"]["worker_id"] is None


@pytest.mark.parametrize("age, status, online", [(1, "running", True), (60, "running", False), (1, "stopped", False)])
def test_worker_online_follows_the_heartbeat(client, age, status, online):
    _beat(client, age_seconds=age, status=status)
    body = client.get("/api/v1/worker").json()
    assert body["online"] is online and body["worker_id"] == "w1"


def test_missing_frontend_build_gives_a_clear_404(client):
    response = client.get("/")
    assert response.status_code == 404 and "npm run build" in response.json()["detail"]


def test_openapi_document_lists_the_system_endpoints():
    paths = build_openapi()["paths"]
    assert {"/api/v1/health", "/api/v1/session", "/api/v1/worker", "/api/v1/diagnostics"} <= set(paths)
    assert not any(path.startswith("/{") for path in paths)


@pytest.mark.skipif(os.name != "nt", reason="requires real Windows ACL APIs and icacls")
def test_diagnostics_reports_root_only_unapproved_acl_and_startup_refuses(client):
    from app.storage.acl import dacl_sddl, file_descriptor, parse_dacl
    from app.storage.paths import DataRootNotPrivateError, SENSITIVE_FOLDERS

    layout = client.app.state.layout
    root = layout.root
    initial = client.get("/api/v1/diagnostics").json()["disk"]
    assert initial["root_access_warnings"] == []
    assert initial["access_warnings"] == {}

    root_before = dacl_sddl(root)
    entries_before = {path.name for path in root.iterdir()}
    sid = "S-1-5-32-573"  # BUILTIN\Event Log Readers exists on Windows.
    subprocess.run(["icacls", str(root), "/grant", f"*{sid}:F"], check=True, capture_output=True)

    root_aces = parse_dacl(file_descriptor(root))
    unapproved_root_aces = [ace for ace in root_aces if ace.sid == sid]
    assert unapproved_root_aces and all(not ace.flags & 0x03 for ace in unapproved_root_aces), \
        "the test grant must apply to DATA_ROOT only, without object/container inheritance"
    root_after_grant = dacl_sddl(root)
    folders_after_grant = {name: dacl_sddl(root / name) for name in SENSITIVE_FOLDERS}
    assert root_after_grant != root_before, "the real root-only test grant must be present"

    diagnosed = client.get("/api/v1/diagnostics").json()["disk"]
    assert any(sid in message for message in diagnosed["root_access_warnings"])
    assert diagnosed["access_warnings"] == {}, "the grant must not inherit into sensitive subfolders"

    with pytest.raises(DataRootNotPrivateError, match=sid):
        layout.ensure()

    assert dacl_sddl(root) == root_after_grant, "startup refusal must leave the root ACL unchanged"
    assert {name: dacl_sddl(root / name) for name in SENSITIVE_FOLDERS} == folders_after_grant
    assert {path.name for path in root.iterdir()} == entries_before
