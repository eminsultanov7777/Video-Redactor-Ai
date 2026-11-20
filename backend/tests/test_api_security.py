from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import cli
from app.config import API_HOST
from app.main import create_app

BASE = "http://127.0.0.1:8765"


@pytest.fixture
def dist(tmp_path):
    folder = tmp_path / "dist"
    (folder / "assets").mkdir(parents=True)
    (folder / "index.html").write_text("<html>studio</html>", encoding="utf-8")
    (folder / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    return folder


@pytest.fixture
def client(settings, dist):
    with TestClient(create_app(settings, frontend_dist=dist), base_url=BASE) as value:
        yield value


def _token(client: TestClient) -> str:
    response = client.get("/api/v1/session", headers={"Sec-Fetch-Site": "same-origin"})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    return response.json()["token"]


def test_api_requires_the_token(client):
    assert client.get("/api/v1/health").status_code == 401
    assert client.get("/api/v1/health", headers={"X-Studio-Token": "wrong"}).status_code == 401
    token = _token(client)
    response = client.get("/api/v1/health", headers={"X-Studio-Token": token})
    assert response.status_code == 200 and response.json()["status"] == "ok"


def test_unknown_api_paths_are_also_protected(client):
    assert client.get("/api/v2/anything").status_code == 401
    assert client.post("/api").status_code == 401


@pytest.mark.parametrize("site", [None, "cross-site", "same-site", "none"])
def test_session_bootstrap_requires_a_same_origin_fetch(client, site):
    headers = {} if site is None else {"Sec-Fetch-Site": site}
    assert client.get("/api/v1/session", headers=headers).status_code == 403


def test_session_bootstrap_is_get_only(client):
    assert client.post("/api/v1/session", headers={"Sec-Fetch-Site": "same-origin"}).status_code == 403


@pytest.mark.parametrize("host", ["evil.example:8765", "127.0.0.1", "127.0.0.1:9999", "0.0.0.0:8765", "[::1]:8765"])
def test_foreign_host_is_refused_everywhere(client, host):
    token = _token(client)
    for path in ("/api/v1/health", "/api/v1/session", "/"):
        response = client.get(path, headers={"Host": host, "X-Studio-Token": token, "Sec-Fetch-Site": "same-origin"})
        assert response.status_code == 403, (host, path)


@pytest.mark.parametrize("origin", ["https://evil.example", "http://127.0.0.1:9999", "null", "http://localhost"])
def test_foreign_origin_is_refused(client, origin):
    token = _token(client)
    response = client.get("/api/v1/health", headers={"Origin": origin, "X-Studio-Token": token})
    assert response.status_code == 403
    response = client.get("/api/v1/session", headers={"Origin": origin, "Sec-Fetch-Site": "same-origin"})
    assert response.status_code == 403


@pytest.mark.parametrize("origin", ["http://127.0.0.1:8765", "http://localhost:8765", "http://127.0.0.1:5173"])
def test_own_and_dev_origins_are_allowed(client, origin):
    token = _token(client)
    assert client.get("/api/v1/health", headers={"Origin": origin, "X-Studio-Token": token}).status_code == 200


def test_no_cors_headers_are_sent(client):
    token = _token(client)
    response = client.get("/api/v1/health", headers={"Origin": "http://127.0.0.1:5173", "X-Studio-Token": token})
    assert not any(name.lower().startswith("access-control-") for name in response.headers)
    preflight = client.options("/api/v1/health", headers={
        "Origin": "https://evil.example", "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "x-studio-token"})
    assert preflight.status_code == 403
    assert not any(name.lower().startswith("access-control-") for name in preflight.headers)


def test_token_persists_across_restarts_and_is_not_logged(settings, dist):
    with TestClient(create_app(settings, frontend_dist=dist), base_url=BASE) as first:
        token = _token(first)
    with TestClient(create_app(settings, frontend_dist=dist), base_url=BASE) as second:
        assert _token(second) == token
    for log in (settings.data_root / "logs").glob("*.log"):
        assert token not in log.read_text(encoding="utf-8")


def test_spa_is_served_without_the_token(client):
    assert client.get("/").text == "<html>studio</html>"
    assert client.get("/research/sources").text == "<html>studio</html>"
    assert client.get("/assets/app.js").text == "console.log(1)"
    assert client.get("/../../secret").text == "<html>studio</html>"


def test_spa_route_never_serves_files_outside_dist(client, dist):
    (dist.parent / "outside.txt").write_text("secret", encoding="utf-8")
    assert "secret" not in client.get("/%2e%2e/outside.txt").text


def test_a_second_api_instance_on_the_same_data_root_is_refused(settings, dist):
    from app.runtime.instance import AlreadyRunningError

    with TestClient(create_app(settings, frontend_dist=dist), base_url=BASE):
        with pytest.raises(AlreadyRunningError), TestClient(create_app(settings, frontend_dist=dist), base_url=BASE):
            pass


def test_serve_binds_only_to_loopback(monkeypatch, settings):
    calls = {}
    monkeypatch.setattr("uvicorn.run", lambda *args, **kwargs: calls.update(kwargs))
    assert cli.main(["serve"]) == 0
    assert calls["host"] == API_HOST == "127.0.0.1"
    assert calls["workers"] == 1
