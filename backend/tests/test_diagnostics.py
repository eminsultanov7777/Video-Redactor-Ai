from __future__ import annotations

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
