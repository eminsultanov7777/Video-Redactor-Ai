"""M2 Batch 6: AI management API and ``ai.provider_test`` jobs.

Every provider call goes through ``httpx.MockTransport``; the autouse
``no_real_network`` fixture refuses any real request. Keys are fake canaries.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.ai.adapters.gemini import GeminiAdapter
from app.ai.adapters.openrouter import OpenRouterAdapter
from app.ai.contracts import UsageAttribution
from app.ai.ledger import LedgerError, UsageLedger
from app.ai.secrets import SecretStoreUnavailableError
from app.ai.service import create_ai_runtime
from app.db.engine import Database, connect_raw
from app.db.models import to_utc_text
from app.jobs.catalog import default_registry
from app.jobs.queue import JobQueue
from app.jobs.runtime import JobRunner
from app.main import build_openapi, create_app
from tests.ai.fakes import InMemorySecretStore

BASE = "http://127.0.0.1:8765"
KEY = "test-only-never-paid-key-b6a1"
KEY_2 = "test-only-never-paid-key-b6b2"
RAW_BODY_CANARY = "raw-provider-body-canary-5e1f"


class Provider:
    """Mocked provider endpoints for both adapters, with per-test behaviour."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.behaviour = "ok"
        self.release = threading.Event()  # set from the test thread

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.behaviour == "hang":
            while not self.release.is_set():
                await asyncio.sleep(0.01)
        if self.behaviour == "timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        if self.behaviour == "down":
            raise httpx.ConnectError("unreachable", request=request)
        if self.behaviour == "unauthorized":
            return httpx.Response(401, json={"error": {"message": RAW_BODY_CANARY, "status": "UNAUTHENTICATED"}})
        if request.url.host == "openrouter.ai":
            return httpx.Response(200, json={"data": {"label": "test", "limit": None}})
        return httpx.Response(200, json={"models": [{"name": "models/gemini-3.8-flash"}]})

    def adapters(self):
        transport = httpx.MockTransport(self.handle)
        return {"gemini": GeminiAdapter(transport=transport), "openrouter": OpenRouterAdapter(transport=transport)}


@pytest.fixture
def provider():
    return Provider()


@pytest.fixture
def store():
    return InMemorySecretStore()


@pytest.fixture
def app_client(settings, tmp_path, provider, store):
    app = create_app(settings, frontend_dist=tmp_path / "no-dist")
    with TestClient(app, base_url=BASE) as client:
        runtime = create_ai_runtime(app.state.database, adapters=provider.adapters(), secret_store_factory=lambda: store)
        app.state.ai_runtime, app.state.ai_gateway = runtime, runtime.gateway
        token = client.get("/api/v1/session", headers={"Sec-Fetch-Site": "same-origin"}).json()["token"]
        client.headers["X-Studio-Token"] = token
        yield app, client


@pytest.fixture
def client(app_client):
    return app_client[1]


def configure(client, provider_id="gemini", key=KEY):
    assert client.put(f"/api/v1/ai/providers/{provider_id}", json={"enabled": True}).status_code == 200
    assert client.put(f"/api/v1/ai/providers/{provider_id}/key", json={"api_key": key}).status_code == 200


def run_worker(app, settings, provider, store, condition, timeout=15.0):
    """Run the real M1 JobRunner (worker side) against the API's database until ``condition``."""
    database: Database = app.state.database
    runtime = create_ai_runtime(database, adapters=provider.adapters(), secret_store_factory=lambda: store)
    queue = JobQueue(database, lease_seconds=settings.job_lease_seconds)
    runner = JobRunner(queue, default_registry(settings), app.state.layout, worker_id="test-worker",
                       poll_seconds=0.01, heartbeat_seconds=0.05, recover_seconds=0.1, ai_gateway=runtime.gateway)

    async def main():
        stop = asyncio.Event()
        task = asyncio.create_task(runner.run(stop))
        deadline = time.monotonic() + timeout
        try:
            while not await asyncio.to_thread(condition):
                assert time.monotonic() < deadline, ("condition not reached", db_rows(app, "SELECT status, error_redacted, cancel_requested FROM jobs"), db_rows(app, "SELECT outcome FROM ai_usage"), db_rows(app, "SELECT message_redacted FROM job_logs"))
                assert not task.done()
                await asyncio.sleep(0.02)
        finally:
            stop.set()
            await asyncio.wait_for(task, 10)

    asyncio.run(main())


def db_rows(app, sql, *args):
    connection = connect_raw(app.state.database.path)
    try:
        return connection.execute(sql, args).fetchall()
    finally:
        connection.close()


def job_status(app, job_id):
    return db_rows(app, "SELECT status FROM jobs WHERE id = ?", job_id)[0][0]


def everything_text(app) -> str:
    """Every text value in every table, to prove a key never reaches SQLite."""
    connection = sqlite3.connect(app.state.database.path)
    try:
        tables = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return json.dumps([connection.execute(f'SELECT * FROM "{name}"').fetchall() for name in tables], default=str)
    finally:
        connection.close()


# --------------------------------------------------------------------------- authentication

@pytest.mark.parametrize("method,path,body", [
    ("get", "/api/v1/ai/providers", None),
    ("put", "/api/v1/ai/providers/gemini", {"enabled": True}),
    ("put", "/api/v1/ai/providers/gemini/key", {"api_key": KEY}),
    ("delete", "/api/v1/ai/providers/gemini/key", None),
    ("post", "/api/v1/ai/providers/gemini/test", {}),
    ("get", "/api/v1/ai/models", None),
    ("put", "/api/v1/ai/default-model", {"model_id": "gemini-3.8-flash"}),
    ("get", "/api/v1/ai/usage", None),
    ("get", "/api/v1/ai/usage/summary", None),
    ("get", "/api/v1/ai/credentials", None),
    ("post", "/api/v1/ai/credentials/cleanup", {"provider_id": "gemini", "confirm": True}),
])
def test_ai_routes_require_the_studio_token_and_a_local_origin(app_client, method, path, body):
    _app, client = app_client
    kwargs = {"json": body} if body is not None else {}
    assert getattr(client, method)(path, headers={"X-Studio-Token": "wrong"}, **kwargs).status_code == 401
    assert getattr(client, method)(path, headers={"Origin": "https://evil.example"}, **kwargs).status_code == 403
    assert getattr(client, method)(path, headers={"Host": "evil.example"}, **kwargs).status_code == 403


def test_no_permissive_cors_and_no_generic_generation_endpoint(client):
    response = client.options("/api/v1/ai/providers", headers={"Origin": "https://evil.example",
                                                               "Access-Control-Request-Method": "GET"})
    assert "access-control-allow-origin" not in response.headers
    paths = build_openapi()["paths"]
    assert not [path for path in paths if "generat" in path or "prompt" in path or "complet" in path]


# --------------------------------------------------------------------------- providers

def test_providers_are_listed_unconfigured_then_enabled_and_disabled(app_client):
    app, client = app_client
    providers = client.get("/api/v1/ai/providers")
    assert providers.headers["cache-control"] == "no-store"
    assert [(p["id"], p["enabled"], p["key_configured"], p["last_test_status"]) for p in providers.json()] == [
        ("gemini", False, False, None), ("openrouter", False, False, None)]

    enabled = client.put("/api/v1/ai/providers/gemini", json={"enabled": True}).json()
    assert enabled["enabled"] is True and enabled["display_name"] == "Google Gemini"
    models = db_rows(app, "SELECT id, availability, enabled, metadata_source, price_currency FROM ai_models ORDER BY id")
    assert models == [("gemini-3.5-flash-lite", "unknown", 1, "curated", None),
                      ("gemini-3.8-flash", "unknown", 1, "curated", None)]
    assert db_rows(app, "SELECT count(*) FROM ai_defaults") == [(0,)]  # enabling never selects a default

    assert client.put("/api/v1/ai/providers/gemini", json={"enabled": False}).json()["enabled"] is False
    assert len(db_rows(app, "SELECT id FROM ai_models")) == 2  # disabling never deletes models


def test_re_enabling_never_modifies_existing_model_rows(app_client):
    app, client = app_client
    client.put("/api/v1/ai/providers/gemini", json={"enabled": True})
    connection = connect_raw(app.state.database.path)
    connection.execute("UPDATE ai_models SET availability='available', display_name='Mine', enabled=0 "
                       "WHERE id='gemini-3.8-flash'")
    connection.commit()
    connection.close()
    client.put("/api/v1/ai/providers/gemini", json={"enabled": False})
    client.put("/api/v1/ai/providers/gemini", json={"enabled": True})
    assert db_rows(app, "SELECT availability, display_name, enabled FROM ai_models WHERE id='gemini-3.8-flash'") == [
        ("available", "Mine", 0)]


@pytest.mark.parametrize("path,body,expected", [
    ("/api/v1/ai/providers/anthropic", {"enabled": True}, 404),
    ("/api/v1/ai/providers/Bad..Id", {"enabled": True}, 422),
    ("/api/v1/ai/providers/gemini", {"enabled": "yes", "extra": 1}, 422),
    ("/api/v1/ai/providers/gemini", {}, 422),
])
def test_provider_updates_are_strict(client, path, body, expected):
    assert client.put(path, json=body).status_code == expected


# --------------------------------------------------------------------------- keys

def test_key_create_replace_and_delete_are_write_only(app_client, store):
    app, client = app_client
    created = client.put("/api/v1/ai/providers/gemini/key", json={"api_key": KEY})
    assert created.status_code == 200 and created.headers["cache-control"] == "no-store"
    body = created.json()
    assert set(body) == {"provider_id", "key_configured", "key_updated_at"} and body["key_configured"] is True
    assert KEY not in created.text and KEY[-4:] not in created.text
    (first_ref,) = db_rows(app, "SELECT secret_ref FROM ai_providers WHERE id='gemini'")[0]
    assert len(first_ref) == 32 and int(first_ref, 16) >= 0
    assert [ref.opaque_id.hex for ref in store._items] == [first_ref]

    replaced = client.put("/api/v1/ai/providers/gemini/key", json={"api_key": KEY_2})
    assert replaced.status_code == 200 and KEY_2 not in replaced.text
    (second_ref,) = db_rows(app, "SELECT secret_ref FROM ai_providers WHERE id='gemini'")[0]
    assert second_ref != first_ref
    assert [(ref.opaque_id.hex, value.get_secret_value()) for ref, value in store._items.items()] == [
        (second_ref, KEY_2)]  # the old credential was removed after activation

    for response in (client.get("/api/v1/ai/providers"), client.get("/api/v1/ai/providers/gemini")):
        assert KEY not in response.text and KEY_2 not in response.text and second_ref not in response.text
    text = everything_text(app)
    assert KEY not in text and KEY_2 not in text

    removed = client.request("DELETE", "/api/v1/ai/providers/gemini/key", json={})
    assert removed.status_code == 200 and removed.json()["key_configured"] is False
    assert store._items == {}
    assert db_rows(app, "SELECT secret_ref, key_updated_at FROM ai_providers WHERE id='gemini'") == [(None, None)]
    assert client.request("DELETE", "/api/v1/ai/providers/gemini/key", json={}).json()["key_configured"] is False  # idempotent


def test_a_key_change_resets_the_last_test_result(app_client):
    app, client = app_client
    configure(client)
    connection = connect_raw(app.state.database.path)
    connection.execute("UPDATE ai_providers SET last_test_status='succeeded', last_tested_at=? WHERE id='gemini'",
                       (to_utc_text(datetime.now(timezone.utc)),))
    connection.commit()
    connection.close()
    client.put("/api/v1/ai/providers/gemini/key", json={"api_key": KEY_2})
    assert client.get("/api/v1/ai/providers/gemini").json()["last_test_status"] is None


@pytest.mark.parametrize("body", [
    {"api_key": f"{KEY} with spaces"},
    {"api_key": KEY + "x" * 600},
    {"api_key": f"é{KEY}"},
    {"api_key": ""},
    {"api_key": 12345},
    {"api_key": KEY, "extra": KEY},
    {"key": KEY},
])
def test_key_validation_errors_never_echo_the_submitted_value(client, store, body):
    response = client.put("/api/v1/ai/providers/gemini/key", json=body)
    assert response.status_code == 422
    assert KEY not in response.text and "12345" not in response.text
    for error in response.json()["detail"]:
        assert set(error) <= {"type", "loc", "msg"}
    assert store._items == {}


def test_key_for_unknown_provider_is_rejected_without_touching_the_store(client, store):
    assert client.put("/api/v1/ai/providers/anthropic/key", json={"api_key": KEY}).status_code == 404
    assert store._items == {}


def test_an_unavailable_credential_store_fails_closed_with_a_generic_error(app_client):
    app, client = app_client

    def unavailable():
        raise SecretStoreUnavailableError()

    runtime = create_ai_runtime(app.state.database, adapters={"gemini": GeminiAdapter()},
                                secret_store_factory=unavailable)
    app.state.ai_runtime = runtime
    response = client.put("/api/v1/ai/providers/gemini/key", json={"api_key": KEY})
    assert response.status_code == 503 and KEY not in response.text
    assert response.json() == {"detail": "the OS credential store is unavailable"}
    assert db_rows(app, "SELECT secret_ref FROM ai_providers") in ([], [(None,)])


def test_a_failing_credential_write_stores_no_reference(client, store, app_client):
    app, _ = app_client
    store.fail_next("put")
    response = client.put("/api/v1/ai/providers/gemini/key", json={"api_key": KEY})
    assert response.status_code == 500 and KEY not in response.text
    assert db_rows(app, "SELECT secret_ref FROM ai_providers") in ([], [(None,)])


# --------------------------------------------------------------------------- models and default

def test_models_are_listed_from_the_curated_catalog_and_registry(client):
    listed = client.get("/api/v1/ai/models").json()
    assert [(m["id"], m["registered"], m["pricing_tier"]) for m in listed] == [
        ("gemini-3.5-flash-lite", False, None), ("gemini-3.8-flash", False, None),
        ("nvidia/nemotron-3-ultra-550b-a55b:free", False, "free"), ("openai/gpt-4o-mini", False, "paid")]
    client.put("/api/v1/ai/providers/openrouter", json={"enabled": True})
    only = client.get("/api/v1/ai/models", params={"provider": "openrouter"}).json()
    assert {(m["id"], m["registered"], m["enabled"], m["availability"]) for m in only} == {
        ("nvidia/nemotron-3-ultra-550b-a55b:free", True, True, "unknown"),
        ("openai/gpt-4o-mini", True, True, "unknown")}
    assert client.get("/api/v1/ai/models", params={"provider": "anthropic"}).status_code == 404


def test_default_model_selection(app_client):
    app, client = app_client
    assert client.get("/api/v1/ai/default-model").json() == {
        "model_id": None, "provider_id": None, "updated_at": None, "usable": False}
    assert client.put("/api/v1/ai/default-model", json={"model_id": "gemini-3.8-flash"}).status_code == 404
    client.put("/api/v1/ai/providers/gemini", json={"enabled": True})
    selected = client.put("/api/v1/ai/default-model", json={"model_id": "gemini-3.8-flash"}).json()
    assert selected["model_id"] == "gemini-3.8-flash" and selected["provider_id"] == "gemini"
    assert selected["usable"] is False  # availability is still unknown: nothing is claimed
    listed = {m["id"]: m["is_default"] for m in client.get("/api/v1/ai/models").json()}
    assert listed["gemini-3.8-flash"] is True and listed["gemini-3.5-flash-lite"] is False

    client.put("/api/v1/ai/providers/gemini", json={"enabled": False})
    assert client.put("/api/v1/ai/default-model", json={"model_id": "gemini-3.5-flash-lite"}).status_code == 409
    assert client.get("/api/v1/ai/default-model").json()["model_id"] == "gemini-3.8-flash"  # unchanged
    assert client.put("/api/v1/ai/default-model", json={"model_id": "../etc"}).status_code == 422
    assert client.put("/api/v1/ai/default-model", json={"model_id": "x", "fallback": "y"}).status_code == 422


# --------------------------------------------------------------------------- provider test jobs

def test_a_provider_test_needs_an_enabled_provider_with_a_key(client):
    assert client.post("/api/v1/ai/providers/anthropic/test", json={}).status_code == 404
    assert client.post("/api/v1/ai/providers/gemini/test", json={}).status_code == 409
    client.put("/api/v1/ai/providers/gemini", json={"enabled": True})
    assert client.post("/api/v1/ai/providers/gemini/test", json={}).json()["detail"] == (
        "provider has no API key configured")
    assert client.post("/api/v1/ai/providers/gemini/test", json={"timeout_seconds": 1}).status_code == 422
    # Not startable through the generic jobs endpoint (it would bypass the checks above).
    assert client.post("/api/v1/jobs", json={"type": "ai.provider_test",
                                             "payload": {"provider_id": "gemini"}}).status_code == 422


@pytest.mark.parametrize("provider_id,host,path", [
    ("gemini", "generativelanguage.googleapis.com", "/v1beta/models"),
    ("openrouter", "openrouter.ai", "/api/v1/key"),
])
def test_successful_connectivity_job(app_client, settings, provider, store, provider_id, host, path):
    app, client = app_client
    configure(client, provider_id)
    queued = client.post(f"/api/v1/ai/providers/{provider_id}/test", json={})
    assert queued.status_code == 202
    job_id = queued.json()["job_id"]
    assert queued.json()["status_url"] == f"/api/v1/jobs/{job_id}"
    job = client.get(f"/api/v1/jobs/{job_id}").json()
    assert job["type"] == "ai.provider_test" and job["payload"] == {"provider_id": provider_id,
                                                                   "timeout_seconds": 30.0}

    run_worker(app, settings, provider, store, lambda: job_status(app, job_id) == "succeeded")

    (request,) = provider.requests
    assert request.method == "GET" and request.url.host == host and request.url.path == path
    assert request.content == b""  # a metadata probe: no prompt, no generation
    if provider_id == "openrouter":
        assert request.headers["authorization"] == f"Bearer {KEY}"
    else:
        assert request.headers["x-goog-api-key"] == KEY
    job = client.get(f"/api/v1/jobs/{job_id}").json()
    assert job["result"] == {"provider_id": provider_id, "status": "succeeded"} and job["attempts"] == 1
    status = client.get(f"/api/v1/ai/providers/{provider_id}").json()
    assert status["last_test_status"] == "succeeded" and status["last_tested_at"] and not status["last_test_error_code"]

    (usage,) = client.get("/api/v1/ai/usage").json()["usage"]
    assert usage | {"id": None, "requested_at": None, "completed_at": None} == {
        "id": None, "provider_id": provider_id, "model_id": None, "purpose": "provider_test",
        "outcome": "succeeded", "error_category": None, "requested_at": None, "completed_at": None,
        "input_tokens": None, "output_tokens": None, "cached_input_tokens": None, "usage_source": "unavailable",
        "cost_nano_units": None, "currency": None, "cost_source": "unavailable", "job_id": job_id,
        "project_id": None}
    logs = client.get(f"/api/v1/jobs/{job_id}/logs").text
    assert KEY not in logs and KEY not in client.get(f"/api/v1/jobs/{job_id}").text
    assert KEY not in everything_text(app)


def test_failed_probe_records_a_safe_failure(app_client, settings, provider, store):
    app, client = app_client
    configure(client)
    provider.behaviour = "unauthorized"
    job_id = client.post("/api/v1/ai/providers/gemini/test", json={}).json()["job_id"]
    run_worker(app, settings, provider, store, lambda: job_status(app, job_id) == "failed")

    job = client.get(f"/api/v1/jobs/{job_id}").json()
    assert job["attempts"] == 1 and len(provider.requests) == 1  # no retry
    assert "authentication" in job["error"] and RAW_BODY_CANARY not in job["error"]
    status = client.get("/api/v1/ai/providers/gemini").json()
    assert (status["last_test_status"], status["last_test_error_code"]) == ("failed", "authentication")
    (usage,) = client.get("/api/v1/ai/usage").json()["usage"]
    assert (usage["outcome"], usage["error_category"], usage["model_id"]) == ("failed", "authentication", None)
    text = everything_text(app) + client.get(f"/api/v1/jobs/{job_id}/logs").text
    assert RAW_BODY_CANARY not in text and KEY not in text


def test_probe_timeout_is_a_safe_failure(app_client, settings, provider, store):
    app, client = app_client
    configure(client, "openrouter")
    provider.behaviour = "timeout"
    job_id = client.post("/api/v1/ai/providers/openrouter/test", json={}).json()["job_id"]
    run_worker(app, settings, provider, store, lambda: job_status(app, job_id) == "failed")
    assert client.get("/api/v1/ai/providers/openrouter").json()["last_test_error_code"] == "timeout"
    (usage,) = client.get("/api/v1/ai/usage").json()["usage"]
    assert (usage["outcome"], usage["error_category"]) == ("timeout", "timeout")


def test_cancelling_a_probe_records_cancelled_and_keeps_the_provider_status(app_client, settings, provider, store):
    app, client = app_client
    configure(client)
    provider.behaviour = "hang"
    job_id = client.post("/api/v1/ai/providers/gemini/test", json={}).json()["job_id"]

    def cancel_once_started():
        if not provider.requests:
            return False
        assert client.post(f"/api/v1/jobs/{job_id}/cancel", json={}).status_code == 200
        return job_status(app, job_id) == "cancelled"

    run_worker(app, settings, provider, store, cancel_once_started)
    assert client.get("/api/v1/ai/providers/gemini").json()["last_test_status"] is None
    (usage,) = client.get("/api/v1/ai/usage").json()["usage"]
    assert (usage["outcome"], usage["error_category"], usage["completed_at"] is not None) == (
        "cancelled", "cancelled", True)


def test_a_provider_outage_does_not_affect_api_health(app_client, settings, provider, store):
    app, client = app_client
    configure(client)
    provider.behaviour = "down"
    job_id = client.post("/api/v1/ai/providers/gemini/test", json={}).json()["job_id"]
    run_worker(app, settings, provider, store, lambda: job_status(app, job_id) == "failed")
    assert client.get("/api/v1/health").status_code == 200
    assert client.get("/api/v1/ai/providers").status_code == 200
    assert client.get("/api/v1/ai/providers/gemini").json()["last_test_error_code"] == "connection"


def test_a_provider_disabled_after_queueing_is_not_contacted(app_client, settings, provider, store):
    app, client = app_client
    configure(client)
    job_id = client.post("/api/v1/ai/providers/gemini/test", json={}).json()["job_id"]
    client.put("/api/v1/ai/providers/gemini", json={"enabled": False})
    run_worker(app, settings, provider, store, lambda: job_status(app, job_id) == "failed")
    assert provider.requests == []
    assert client.get("/api/v1/ai/usage").json()["usage"] == []  # no outbound attempt, no ledger row
    assert "configuration" in client.get(f"/api/v1/jobs/{job_id}").json()["error"]


def test_a_key_replaced_during_the_probe_does_not_receive_the_old_result(app_client, settings, provider, store):
    app, client = app_client
    configure(client)
    provider.behaviour = "hang"
    job_id = client.post("/api/v1/ai/providers/gemini/test", json={}).json()["job_id"]

    def replace_then_release():
        if provider.requests and not provider.release.is_set():
            client.put("/api/v1/ai/providers/gemini/key", json={"api_key": KEY_2})
            provider.release.set()
        return job_status(app, job_id) == "succeeded"

    run_worker(app, settings, provider, store, replace_then_release)
    assert client.get("/api/v1/ai/providers/gemini").json()["last_test_status"] is None


# --------------------------------------------------------------------------- ledger

def test_ledger_provider_test_rows_must_use_the_provider_test_purpose(app_client):
    app, _client = app_client
    ledger = UsageLedger(app.state.database)
    attribution = UsageAttribution(purpose="script_draft", gateway_request_id=uuid4(), idempotency_key="k-1")
    with pytest.raises(LedgerError):
        ledger.begin_provider_test("gemini", attribution, str(uuid4()))


def _insert_usage(app, **values):
    now = datetime.now(timezone.utc)
    fields = {"id": str(uuid4()), "idempotency_key": str(uuid4()), "provider_id": "gemini", "model_id": None,
              "requested_at": to_utc_text(now), "outcome": "succeeded", "usage_source": "unavailable",
              "cost_source": "unavailable", "purpose": "provider_test", "gateway_request_id": "g",
              "completed_at": to_utc_text(now), **values}
    connection = connect_raw(app.state.database.path)
    connection.execute(f"INSERT INTO ai_usage ({', '.join(fields)}) VALUES ({', '.join('?' for _ in fields)})",
                       tuple(fields.values()))
    connection.commit()
    connection.close()


def test_usage_summary_keeps_unknown_values_and_currencies_apart(app_client):
    app, client = app_client
    client.put("/api/v1/ai/providers/gemini", json={"enabled": True})
    model = {"model_id": "gemini-3.8-flash", "purpose": "script_draft"}
    _insert_usage(app, **model, input_tokens=100, output_tokens=10, usage_source="provider_reported",
                  cost_nano_units=500, currency="USD", cost_source="provider_reported")
    _insert_usage(app, **model, input_tokens=50, output_tokens=5, usage_source="provider_reported",
                  cost_nano_units=700, currency="EUR", cost_source="provider_reported")
    _insert_usage(app, **model, outcome="failed", error_category="timeout")
    _insert_usage(app)  # a model-less provider test

    summary = client.get("/api/v1/ai/usage/summary").json()
    groups = {group["model_id"]: group for group in summary["groups"]}
    flash = groups["gemini-3.8-flash"]
    assert (flash["attempts"], flash["succeeded"], flash["input_tokens"], flash["output_tokens"]) == (3, 2, 150, 15)
    assert flash["attempts_with_unknown_usage"] == 1 and flash["attempts_with_unknown_cost"] == 1
    assert flash["costs"] == [{"currency": "EUR", "cost_nano_units": 700, "attempts": 1},
                              {"currency": "USD", "cost_nano_units": 500, "attempts": 1}]
    probe = groups[None]
    assert (probe["attempts"], probe["input_tokens"], probe["costs"], probe["attempts_with_unknown_cost"]) == (
        1, None, [], 1)

    future = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    assert client.get("/api/v1/ai/usage/summary", params={"since": future}).json()["groups"] == []
    assert client.get("/api/v1/ai/usage/summary", params={"since": "2026-01-01T00:00:00"}).status_code == 422


def test_usage_listing_filters_and_pages(app_client):
    app, client = app_client
    client.put("/api/v1/ai/providers/gemini", json={"enabled": True})
    for _ in range(3):
        _insert_usage(app)
    _insert_usage(app, model_id="gemini-3.8-flash", purpose="script_draft", outcome="failed", error_category="unknown")
    first = client.get("/api/v1/ai/usage", params={"limit": 2}).json()
    assert len(first["usage"]) == 2 and first["next_cursor"]
    second = client.get("/api/v1/ai/usage", params={"limit": 2, "cursor": first["next_cursor"]}).json()
    assert len(second["usage"]) == 2 and second["next_cursor"] is None
    ids = [row["id"] for row in first["usage"] + second["usage"]]
    assert len(set(ids)) == 4
    assert len(client.get("/api/v1/ai/usage", params={"purpose": "provider_test"}).json()["usage"]) == 3
    assert len(client.get("/api/v1/ai/usage", params={"outcome": "failed"}).json()["usage"]) == 1
    assert client.get("/api/v1/ai/usage", params={"cursor": "nonsense"}).status_code == 422
    assert client.get("/api/v1/ai/usage", params={"outcome": "exploded"}).status_code == 422


def test_the_job_payload_accepts_only_the_provider_and_a_bounded_timeout(app_client):
    app, _client = app_client
    registry = app.state.registry
    assert registry.validate_payload("ai.provider_test", {"provider_id": "gemini"}) == {
        "provider_id": "gemini", "timeout_seconds": 30.0}
    for payload in ({"provider_id": "gemini", "api_key": KEY}, {"provider_id": "gemini", "timeout_seconds": 0},
                    {"provider_id": "gemini", "timeout_seconds": 121}, {"provider_id": "../x"}, {}):
        with pytest.raises(Exception) as caught:
            registry.validate_payload("ai.provider_test", payload)
        assert KEY not in str(caught.value)
    spec = registry.get("ai.provider_test")
    assert (spec.user_startable, spec.max_attempts, spec.retry_policy.value, spec.heavy) == (False, 1, "fail", False)
