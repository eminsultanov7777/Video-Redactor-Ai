"""M2 Batch 8.6 release verification (mocked providers only; no network, no real credentials).

* Safe release option: destructive credential cleanup is disabled unless explicitly enabled.
* Migrations: an M1-era database upgrades to head with a verified backup and exact model parity, and a
  head → M1 → head round trip keeps M1 data.
* End-to-end: enable Gemini → save a key → provider test job → model check job → default model → a
  generation through the gateway in the real JobRunner → ledger rows with honest NULLs → usage summary.
* Secret-leak scans: the key canary, the prompt canary, credential target names and the namespace never
  appear in API responses, the OpenAPI document, logs, backups, the SQLite files or job rows.
* API contract: every ``/api/v1/ai`` route requires the studio token and a local origin; validation
  errors on AI routes never echo input.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import sqlite3
import time
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict

import app.ai.secrets as secrets_module
from app.ai.adapters.gemini import GeminiAdapter
from app.ai.adapters.openrouter import OpenRouterAdapter
from app.ai.contracts import GenerationRequest, MessageRole, ModelReference, PromptMessage, UsageAttribution
from app.ai.ownership import read_namespace
from app.ai.secrets import WindowsCredentialManagerSecretStore
from app.ai.service import create_ai_runtime
from app.config import Settings
from app.db.backup import create_backup
from app.db.schema import alembic_config, current_revision, head_revision
from app.jobs.catalog import default_registry
from app.jobs.queue import JobQueue
from app.jobs.runtime import JobRunner, JobType
from app.jobs.states import RetryPolicy
from app.main import build_openapi, create_app
from tests.ai.fakes import FakeWin32Cred

BASE = "http://127.0.0.1:8765"
KEY_CANARY = "AIza-release-canary-key-5e7c1d"
PROMPT_CANARY = "release-prompt-canary-81f2"
ANSWER_CANARY = "release-answer-canary-3b9a"
FLASH = "gemini-3.8-flash"


# --------------------------------------------------------------------------- safe release option

def test_credential_cleanup_is_disabled_by_default(settings):
    assert Settings().enable_credential_cleanup is False
    assert "ai.credential_cleanup" not in default_registry(settings).names(heavy=False)


def test_credential_cleanup_can_be_enabled_explicitly(monkeypatch, settings):
    monkeypatch.setenv("STUDIO_ENABLE_CREDENTIAL_CLEANUP", "1")
    assert "ai.credential_cleanup" in default_registry(Settings()).names(heavy=False)


# --------------------------------------------------------------------------- migrations

def test_an_m1_era_database_upgrades_to_head_with_parity_and_then_runs_m2(layout, settings, monkeypatch):
    from alembic import command

    from app import cli
    from app.ai.ownership import CredentialOwnership, OwnershipStatus
    from app.db.backup import verify_backup
    from app.db.engine import Database
    from tests.test_db_baseline import check_constraint_names, model_check_constraint_names, schema_differences

    path = layout.database_path
    path.parent.mkdir(parents=True, exist_ok=True)
    command.upgrade(alembic_config(path), "0002")  # the schema M1 shipped
    connection = sqlite3.connect(path)
    connection.execute("INSERT INTO settings VALUES ('m1.setting', '\"kept\"', '2026-11-20T00:00:00.000000Z')")
    connection.execute("INSERT INTO jobs (id, type, status, retry_policy, created_at) "
                       "VALUES ('job-m1', 'system.backup', 'succeeded', 'resume', '2026-11-20T00:00:00.000000Z')")
    connection.commit()
    connection.close()

    assert cli.main(["db", "upgrade"]) == 0
    assert current_revision(path) == head_revision()
    assert schema_differences(path) == [] and check_constraint_names(path) == model_check_constraint_names()
    backups = list(layout.folder("backups").glob("*.sqlite"))
    assert len(backups) == 1 and verify_backup(backups[0]).revision == "0002"
    connection = sqlite3.connect(path)
    assert connection.execute("SELECT value_json FROM settings WHERE key='m1.setting'").fetchone() == ('"kept"',)
    assert connection.execute("SELECT status FROM jobs WHERE id='job-m1'").fetchone() == ("succeeded",)
    connection.close()

    database = Database(path)
    try:  # the upgraded installation gets its credential namespace without any migration
        access = CredentialOwnership(database, layout.root, standard_root=layout.root).resolve()
        assert access.status is OwnershipStatus.OWNED and read_namespace(database) == access.namespace
    finally:
        database.dispose()


def test_head_to_m1_and_back_keeps_m1_data(layout):
    from alembic import command

    from app.db.schema import ensure_database
    from tests.test_db_baseline import schema_differences

    path = layout.database_path
    ensure_database(path)
    connection = sqlite3.connect(path)
    connection.execute("INSERT INTO settings VALUES ('ai.credential_namespace', '\"0123456789abcdef0123456789abcdef\"', "
                       "'2026-11-21T00:00:00.000000Z')")
    connection.execute("INSERT INTO jobs (id, type, status, retry_policy, created_at) "
                       "VALUES ('job-keep', 'system.backup', 'queued', 'resume', '2026-11-21T00:00:00.000000Z')")
    connection.execute("INSERT INTO ai_providers (id, enabled, config_json, created_at, updated_at) "
                       "VALUES ('gemini', 1, '{}', '2026-11-21T00:00:00.000000Z', '2026-11-21T00:00:00.000000Z')")
    connection.commit()
    connection.close()

    command.downgrade(alembic_config(path), "0002")
    connection = sqlite3.connect(path)
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert not {name for name in tables if name.startswith("ai_")}
    assert connection.execute("SELECT id FROM jobs").fetchall() == [("job-keep",)]
    connection.close()
    command.upgrade(alembic_config(path), "head")
    assert current_revision(path) == head_revision() and schema_differences(path) == []
    connection = sqlite3.connect(path)
    assert connection.execute("SELECT id FROM jobs").fetchall() == [("job-keep",)]
    # The namespace is a settings row, untouched by schema migrations.
    assert connection.execute("SELECT value_json FROM settings WHERE key='ai.credential_namespace'").fetchone()
    connection.close()


# --------------------------------------------------------------------------- end-to-end with leak scans

class MockGemini:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.url.host == "generativelanguage.googleapis.com"
        path = request.url.path
        if path == "/v1beta/models" and request.method == "GET":
            return httpx.Response(200, json={"models": [{"name": f"models/{FLASH}"}]})
        if path == f"/v1beta/models/{FLASH}" and request.method == "GET":
            return httpx.Response(200, json={"name": f"models/{FLASH}", "baseModelId": FLASH, "version": "001",
                                             "supportedGenerationMethods": ["generateContent"]})
        if path == f"/v1beta/models/{FLASH}:generateContent" and request.method == "POST":
            return httpx.Response(200, json={
                "candidates": [{"content": {"role": "model", "parts": [{"text": ANSWER_CANARY}]},
                                "finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": 11, "candidatesTokenCount": 7, "totalTokenCount": 18},
                "modelVersion": FLASH, "responseId": "resp-release-1",
            })
        return httpx.Response(404, json={"error": {"code": 404, "status": "NOT_FOUND"}})


class GenerateResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    characters: int


async def release_generation(ctx) -> GenerateResult:
    """A test-only consumer of the gateway (M3 will add real ones)."""
    response = await ctx.ai_gateway.generate(
        GenerationRequest(model=ModelReference(provider_id="gemini", model_id=FLASH),
                          messages=(PromptMessage(role=MessageRole.USER, content=PROMPT_CANARY),),
                          max_output_tokens=64),
        attribution=UsageAttribution(purpose="release_check", gateway_request_id=uuid4(),
                                     idempotency_key=f"release:{ctx.job.id}", job_id=ctx.job.id),
        timeout_seconds=30,
    )
    return GenerateResult(characters=len(response.text))


@pytest.fixture
def wincred(monkeypatch) -> FakeWin32Cred:
    api = FakeWin32Cred()
    monkeypatch.setattr(secrets_module.sys, "platform", "win32")
    original_import = importlib.import_module
    monkeypatch.setattr(secrets_module.importlib, "import_module",
                        lambda name, *a, **k: api if name == "win32cred" else original_import(name, *a, **k))
    return api


def _runtime(app, mock: MockGemini, tmp_path):
    transport = httpx.MockTransport(mock.handle)
    return create_ai_runtime(
        app.state.database,
        adapters={"gemini": GeminiAdapter(transport=transport), "openrouter": OpenRouterAdapter(transport=transport)},
        data_root=app.state.layout.root, standard_root=tmp_path / "standard",
        secret_store_builder=lambda ns, *, legacy_access: WindowsCredentialManagerSecretStore(
            ns, legacy_access=legacy_access),
    )


def test_end_to_end_mocked_workflow_with_secret_leak_scans(settings, tmp_path, wincred, caplog):
    import logging

    caplog.set_level(logging.DEBUG)
    mock = MockGemini()
    app = create_app(settings, frontend_dist=tmp_path / "no-dist")
    responses: list[str] = []
    with TestClient(app, base_url=BASE) as client:
        runtime = _runtime(app, mock, tmp_path)
        app.state.ai_runtime, app.state.ai_gateway = runtime, runtime.gateway
        token = client.get("/api/v1/session", headers={"Sec-Fetch-Site": "same-origin"}).json()["token"]
        client.headers["X-Studio-Token"] = token

        def call(method, path, **kwargs):
            response = client.request(method, path, **kwargs)
            responses.append(f"{method} {path} {response.status_code} {dict(response.headers)} {response.text}")
            assert response.status_code < 400, (path, response.text)
            return response

        def run_jobs(*job_ids):
            registry = default_registry(settings)
            registry.register(JobType("test.release_generation", release_generation, RetryPolicy.FAIL,
                                      result_model=GenerateResult, max_attempts=1))
            worker_runtime = _runtime(app, mock, tmp_path)  # the worker resolves ownership on its own
            queue = JobQueue(app.state.database, lease_seconds=settings.job_lease_seconds)
            runner = JobRunner(queue, registry, app.state.layout, worker_id="release-worker", poll_seconds=0.01,
                               heartbeat_seconds=0.05, recover_seconds=0.1, ai_gateway=worker_runtime.gateway)

            async def main():
                stop = asyncio.Event()
                task = asyncio.create_task(runner.run(stop))
                deadline = time.monotonic() + 20
                try:
                    while any(queue.get(job_id).status not in ("succeeded", "failed", "cancelled")
                              for job_id in job_ids):
                        assert time.monotonic() < deadline
                        await asyncio.sleep(0.02)
                finally:
                    stop.set()
                    await asyncio.wait_for(task, 10)

            asyncio.run(main())
            return registry, queue

        # 1. configure
        call("PUT", "/api/v1/ai/providers/gemini", json={"enabled": True})
        call("PUT", "/api/v1/ai/providers/gemini/key", json={"api_key": KEY_CANARY})
        assert call("GET", "/api/v1/ai/credentials/ownership").json()["status"] == "owned"
        # 2. provider test job, then model check job (worker)
        test_job = call("POST", "/api/v1/ai/providers/gemini/test", json={}).json()["job_id"]
        run_jobs(test_job)
        assert call("GET", f"/api/v1/jobs/{test_job}").json()["status"] == "succeeded"
        check_job = call("POST", "/api/v1/ai/models/check", json={"model_id": FLASH}).json()["job_id"]
        run_jobs(check_job)
        assert call("GET", f"/api/v1/jobs/{check_job}").json()["result"]["availability"] == "available"
        # 3. default model, then generation through the gateway
        assert call("PUT", "/api/v1/ai/default-model", json={"model_id": FLASH}).json()["usable"] is True
        registry, queue = run_jobs()
        generation = registry.enqueue(queue, "test.release_generation")
        run_jobs(generation.id)
        assert queue.get(generation.id).status == "succeeded"
        assert json.loads(queue.get(generation.id).result_json) == {"characters": len(ANSWER_CANARY)}
        # 4. ledger: one row per outbound attempt, honest NULLs
        usage = call("GET", "/api/v1/ai/usage").json()["usage"]
        by_purpose = {row["purpose"]: row for row in usage}
        assert set(by_purpose) == {"provider_test", "model_check", "release_check"} and len(usage) == 3
        assert by_purpose["provider_test"]["model_id"] is None
        assert by_purpose["provider_test"]["input_tokens"] is None and by_purpose["model_check"]["cost_nano_units"] is None
        assert by_purpose["release_check"]["input_tokens"] == 11 and by_purpose["release_check"]["output_tokens"] == 7
        assert by_purpose["release_check"]["cost_nano_units"] is None  # no price configured: unknown, not zero
        groups = call("GET", "/api/v1/ai/usage/summary").json()["groups"]
        assert sum(group["attempts"] for group in groups) == 3
        assert all(group["costs"] == [] for group in groups)
        assert sum(group["attempts_with_unknown_cost"] for group in groups) == 3
        # 5. every read endpoint once more, for the scan
        for path in ("/api/v1/ai/providers", "/api/v1/ai/models", "/api/v1/ai/credentials", "/api/v1/dashboard",
                     "/api/v1/diagnostics", "/api/v1/jobs", f"/api/v1/jobs/{generation.id}/logs",
                     f"/api/v1/jobs/{test_job}/logs", f"/api/v1/jobs/{check_job}/logs"):
            call("GET", path)
        assert call("GET", "/api/v1/ai/credentials").json()["cleanup_enabled"] is False
        namespace = read_namespace(app.state.database)
        backup = create_backup(app.state.layout.database_path, app.state.layout.folder("backups"))
        layout = app.state.layout

    assert len(mock.requests) == 3 and all(KEY_CANARY not in str(request.url) for request in mock.requests)
    targets = [item for item in wincred.items if item.startswith("GTA6MediaStudio:ai:v2:")]
    assert len(targets) == 1  # the only credential is in Credential Manager

    forbidden_everywhere = [KEY_CANARY, PROMPT_CANARY, ANSWER_CANARY, "GTA6MediaStudio:ai:v"]
    surfaces = {
        "API responses": "\n".join(responses),
        "OpenAPI": json.dumps(build_openapi()),
        "log records": "\n".join(record.getMessage() for record in caplog.records),
        "log files": "\n".join(path.read_text(encoding="utf-8", errors="replace")
                               for path in layout.folder("logs").rglob("*") if path.is_file()),
    }
    for name, text in surfaces.items():
        for secret in forbidden_everywhere + [namespace]:
            assert secret not in text, f"{secret[:12]}… leaked into {name}"
    assert Path(backup.path).is_file()
    database_files = [layout.database_path, *layout.database_path.parent.glob("studio.sqlite-*"), Path(backup.path)]
    for path in database_files:
        if path.exists():
            raw = path.read_bytes()
            for secret in forbidden_everywhere:
                for encoding in ("utf-8", "utf-16-le"):
                    assert secret.encode(encoding) not in raw, f"{secret[:12]}… found in {path.name}"


# --------------------------------------------------------------------------- API contract

def _ai_operations():
    for path, item in build_openapi()["paths"].items():
        if path.startswith("/api/v1/ai"):
            for method in item:
                yield method.upper(), path.replace("{provider_id}", "gemini")


def test_every_ai_route_in_the_contract_requires_the_token_and_a_local_origin(settings, tmp_path):
    operations = sorted(set(_ai_operations()))
    assert len(operations) >= 18  # every AI operation in the contract (18 at M2)
    app = create_app(settings, frontend_dist=tmp_path / "no-dist")
    with TestClient(app, base_url=BASE) as client:
        token = client.get("/api/v1/session", headers={"Sec-Fetch-Site": "same-origin"}).json()["token"]
        for method, path in operations:
            body = {} if method in ("POST", "PUT", "DELETE") else None
            kwargs = {"json": body} if body is not None else {}
            assert client.request(method, path, **kwargs).status_code == 401, (method, path)
            assert client.request(method, path, headers={"X-Studio-Token": token, "Origin": "https://evil.example"},
                                  **kwargs).status_code == 403, (method, path)
            assert client.request(method, path, headers={"X-Studio-Token": token, "Host": "evil.example"},
                                  **kwargs).status_code == 403, (method, path)


def test_ai_validation_errors_never_echo_input_and_secret_routes_are_not_cached(settings, tmp_path):
    app = create_app(settings, frontend_dist=tmp_path / "no-dist")
    with TestClient(app, base_url=BASE) as client:
        token = client.get("/api/v1/session", headers={"Sec-Fetch-Site": "same-origin"}).json()["token"]
        client.headers["X-Studio-Token"] = token
        for method, path, body in (
            ("PUT", "/api/v1/ai/providers/gemini/key", {"api_key": KEY_CANARY + " with space", "extra": KEY_CANARY}),
            ("POST", "/api/v1/ai/credentials/cleanup", {"provider_id": "gemini", "confirm": KEY_CANARY}),
            ("POST", "/api/v1/ai/credentials/ownership/confirm", {"confirm": KEY_CANARY}),
        ):
            response = client.request(method, path, json=body)
            assert response.status_code == 422 and KEY_CANARY not in response.text
            assert response.headers["cache-control"] == "no-store"
        disabled = client.post("/api/v1/ai/credentials/cleanup", json={"provider_id": "gemini", "confirm": True})
        assert disabled.status_code == 409 and disabled.json()["detail"] == "credential cleanup is disabled in this release"
        assert client.get("/api/v1/ai/credentials/ownership").headers["cache-control"] == "no-store"


def test_openapi_has_no_generation_or_secret_returning_routes():
    document = build_openapi()
    paths = document["paths"]
    assert not [path for path in paths if any(word in path for word in ("generat", "prompt", "complet"))]
    for name, schema in document["components"]["schemas"].items():
        properties = schema.get("properties", {})
        if name.endswith("Out"):
            assert not {"api_key", "secret", "secret_ref", "namespace", "target"} & set(properties), name
