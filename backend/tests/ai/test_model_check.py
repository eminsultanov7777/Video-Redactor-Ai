"""M2 Batch 8.2: explicit Gemini model availability checks (``ai.model_check``).

Mocked HTTP only (``httpx.MockTransport``); the autouse ``no_real_network`` fixture refuses any
real request. Keys are fake canaries. No prompt is ever sent.
"""

from __future__ import annotations

import asyncio
import json
import time
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from app.ai.adapters.base import ModelAvailabilityChecker
from app.ai.adapters.gemini import GeminiAdapter
from app.ai.adapters.openrouter import OpenRouterAdapter
from app.ai.catalog import GEMINI_MODELS
from app.ai.contracts import ModelAvailability, ModelReference, UsageAttribution
from app.ai.errors import ProviderError, ProviderErrorCategory
from app.ai.ledger import LedgerError, UsageLedger
from app.db.engine import connect_raw
from app.jobs.catalog import default_registry
from app.jobs.queue import JobQueue
from app.jobs.runtime import JobRunner
from tests.ai.test_ai_management import (  # noqa: F401  (fixtures are used by name)
    KEY,
    KEY_2,
    RAW_BODY_CANARY,
    Provider,
    app_client,
    client,
    configure,
    db_rows,
    everything_text,
    job_status,
    run_worker,
    store,
)

FLASH = "gemini-3.8-flash"
FLASH_INFO = next(model for model in GEMINI_MODELS if model.model_id == FLASH).model_info()


class MetadataProvider(Provider):
    """Mocked Gemini ``models.get`` (and the Batch 6 endpoints) with per-test behaviour."""

    def __init__(self) -> None:
        super().__init__()
        self.model_body: object = {
            "name": f"models/{FLASH}", "baseModelId": FLASH, "version": "001",
            "inputTokenLimit": 1048576, "outputTokenLimit": 65536,
            "supportedGenerationMethods": ["generateContent", "countTokens"],
        }

    async def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "generativelanguage.googleapis.com" and request.url.path.startswith("/v1beta/models/"):
            self.requests.append(request)
            if self.behaviour == "hang":
                while not self.release.is_set():
                    await asyncio.sleep(0.01)
            if self.behaviour == "timeout":
                raise httpx.ReadTimeout("timed out", request=request)
            if self.behaviour == "missing":
                return httpx.Response(404, json={"error": {"code": "model_not_found", "message": RAW_BODY_CANARY}})
            if self.behaviour == "generic_404":
                return httpx.Response(404, json={"error": {"code": 404, "status": "NOT_FOUND",
                                                           "message": RAW_BODY_CANARY}})
            if self.behaviour == "unauthorized":
                return httpx.Response(401, json={"error": {"message": RAW_BODY_CANARY}})
            if self.behaviour == "garbage":
                return httpx.Response(200, content=b"not json")
            return httpx.Response(200, json=self.model_body)
        return await super().handle(request)


@pytest.fixture
def provider():
    return MetadataProvider()


def model_row(app, model_id=FLASH):
    return db_rows(app, "SELECT availability, last_validated_at FROM ai_models WHERE id = ?", model_id)[0]


def start_check(client, model_id=FLASH):
    response = client.post("/api/v1/ai/models/check", json={"model_id": model_id})
    assert response.status_code == 202, response.text
    return response.json()["job_id"]


def ledger(app):
    return db_rows(app, "SELECT provider_id, model_id, purpose, outcome, error_category, input_tokens, output_tokens, "
                        "cached_input_tokens, usage_source, cost_nano_units, currency, cost_source, job_id FROM ai_usage "
                        "WHERE purpose = 'model_check'")


# --------------------------------------------------------------------------- Gemini adapter


class Recorder:
    def __init__(self, response) -> None:
        self.requests: list[httpx.Request] = []
        self.response = response
        self.transport = httpx.MockTransport(self.handle)

    def handle(self, request):
        self.requests.append(request)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


async def check(response) -> tuple[ModelAvailability, Recorder]:
    recorder = Recorder(response)
    result = await GeminiAdapter(transport=recorder.transport).check_model(
        FLASH_INFO, credential=SecretStr(KEY), timeout_seconds=5)
    return result, recorder


async def test_metadata_listing_generate_content_is_available():
    body = {"name": f"models/{FLASH}", "supportedGenerationMethods": ["generateContent"]}
    result, recorder = await check(httpx.Response(200, json=body))
    assert result == ModelAvailability(model_id=FLASH, available=True)
    (sent,) = recorder.requests
    assert sent.method == "GET" and sent.url.path == f"/v1beta/models/{FLASH}" and not sent.url.query
    assert sent.headers["x-goog-api-key"] == KEY and KEY not in str(sent.url) and sent.content == b""


async def test_a_versioned_name_is_the_same_model():
    body = {"name": f"models/{FLASH}-001", "supportedGenerationMethods": ["generateContent"]}
    assert (await check(httpx.Response(200, json=body)))[0].available is True


async def test_a_model_without_generate_content_is_unavailable_for_text_generation_not_missing():
    body = {"name": f"models/{FLASH}", "supportedGenerationMethods": ["embedContent"]}
    result = (await check(httpx.Response(200, json=body)))[0]
    assert result == ModelAvailability(model_id=FLASH, available=False, reason="no_text_generation")


def test_the_reason_must_match_availability():
    with pytest.raises(ValueError):
        ModelAvailability(model_id=FLASH, available=False)
    with pytest.raises(ValueError):
        ModelAvailability(model_id=FLASH, available=True, reason="not_found")


@pytest.mark.parametrize("body", [
    {"error": {"code": "model_not_found", "message": RAW_BODY_CANARY}},
    {"error": {"code": 404, "status": "MODEL_NOT_FOUND"}},
    {"error": {"code": 404, "status": "NOT_FOUND", "details": [{"reason": "MODEL_NOT_FOUND"}]}},
])
async def test_an_explicit_model_not_found_404_is_unavailable(body):
    result, recorder = await check(httpx.Response(404, json=body))
    assert result == ModelAvailability(model_id=FLASH, available=False, reason="not_found")
    assert len(recorder.requests) == 1


@pytest.mark.parametrize("response", [
    httpx.Response(404, json={"error": {"code": "not_found", "message": "Verify the resource path"}}),
    httpx.Response(404, json={"error": {"code": 404, "status": "NOT_FOUND", "message": RAW_BODY_CANARY}}),
    httpx.Response(404, json={"error": {"code": 404, "message": f"models/{FLASH} is not found"}}),
    httpx.Response(404, json={"error": {"code": "MODEL_NOT_FOUND_ISH"}}),
    httpx.Response(404, json={"error": "model_not_found"}),
    httpx.Response(404, json=["model_not_found"]),
    httpx.Response(404, content=b"<html>Not Found</html>"),
    httpx.Response(404, content=b""),
    httpx.Response(404, content=b"{" + b"x" * (64 * 1024)),
])
async def test_a_generic_ambiguous_or_malformed_404_is_inconclusive(response):
    with pytest.raises(ProviderError) as caught:
        await check(response)
    assert caught.value.category is ProviderErrorCategory.CONFIGURATION
    assert RAW_BODY_CANARY not in str(caught.value) and caught.value.__cause__ is None


@pytest.mark.parametrize("response", [
    httpx.Response(200, content=b"not json"),
    httpx.Response(200, json=[]),
    httpx.Response(200, json={"name": "models/gemini-other", "supportedGenerationMethods": ["generateContent"]}),
    httpx.Response(200, json={"name": f"models/{FLASH}x", "supportedGenerationMethods": ["generateContent"]}),
    httpx.Response(200, json={"name": f"models/{FLASH}"}),
    httpx.Response(200, json={"name": f"models/{FLASH}", "supportedGenerationMethods": "generateContent"}),
    httpx.Response(200, json={"name": f"models/{FLASH}", "supportedGenerationMethods": [1]}),
    httpx.Response(302, headers={"location": "https://example.invalid/"}),
    httpx.Response(200, content=b"x" * (5 * 1024 * 1024)),
])
async def test_malformed_metadata_is_inconclusive(response):
    with pytest.raises(ProviderError) as caught:
        await check(response)
    assert caught.value.category is ProviderErrorCategory.RESPONSE_INVALID


@pytest.mark.parametrize("response,category", [
    (httpx.Response(401, json={"error": {"message": RAW_BODY_CANARY}}), ProviderErrorCategory.AUTHENTICATION),
    (httpx.Response(403, json={}), ProviderErrorCategory.PERMISSION),
    (httpx.Response(429, json={}), ProviderErrorCategory.RATE_LIMITED),
    (httpx.Response(500, json={}), ProviderErrorCategory.PROVIDER_UNAVAILABLE),
    (httpx.ReadTimeout("slow"), ProviderErrorCategory.TIMEOUT),
    (httpx.ConnectError("down"), ProviderErrorCategory.CONNECTION),
])
async def test_provider_errors_are_inconclusive_and_safe(response, category):
    with pytest.raises(ProviderError) as caught:
        await check(response)
    assert caught.value.category is category
    assert RAW_BODY_CANARY not in str(caught.value) and KEY not in str(caught.value)
    assert caught.value.__cause__ is None


def test_only_gemini_can_check_models_from_metadata():
    assert isinstance(GeminiAdapter(), ModelAvailabilityChecker)
    assert not isinstance(OpenRouterAdapter(), ModelAvailabilityChecker)  # Batch 8.3


# --------------------------------------------------------------------------- jobs, ledger, API


def test_a_successful_check_marks_only_that_model_available_and_is_ledgered(app_client, settings, provider, store):
    app, client = app_client
    configure(client)
    job_id = start_check(client)
    job = client.get(f"/api/v1/jobs/{job_id}").json()
    assert job["type"] == "ai.model_check" and job["payload"] == {"model_id": FLASH, "timeout_seconds": 30.0}

    run_worker(app, settings, provider, store, lambda: job_status(app, job_id) == "succeeded")

    assert client.get(f"/api/v1/jobs/{job_id}").json()["result"] == {
        "model_id": FLASH, "availability": "available", "reason": None, "recorded": True}
    availability, validated = model_row(app)
    assert availability == "available" and validated is not None
    assert model_row(app, "gemini-3.5-flash-lite") == ("unknown", None)  # never inferred for other models
    assert ledger(app) == [("gemini", FLASH, "model_check", "succeeded", None, None, None, None,
                            "unavailable", None, None, "unavailable", job_id)]
    (request,) = provider.requests
    assert request.method == "GET" and request.url.path == f"/v1beta/models/{FLASH}" and request.content == b""
    listed = {model["id"]: model for model in client.get("/api/v1/ai/models").json()}
    assert listed[FLASH]["availability"] == "available" and listed[FLASH]["last_validated_at"]
    assert client.get("/api/v1/ai/providers/gemini").json()["last_test_status"] is None  # not a key test
    assert KEY not in everything_text(app) and KEY not in client.get(f"/api/v1/jobs/{job_id}/logs").text

    # Generation is now permitted for this model only (the gateway's own availability gate).
    runtime = app.state.ai_runtime
    assert runtime.manager.resolve_model(ModelReference(provider_id="gemini", model_id=FLASH)).provider_model_id == FLASH
    with pytest.raises(ProviderError):
        runtime.manager.resolve_model(ModelReference(provider_id="gemini", model_id="gemini-3.5-flash-lite"))


def test_a_provider_connectivity_test_never_changes_model_availability(app_client, settings, provider, store):
    app, client = app_client
    configure(client)
    job_id = client.post("/api/v1/ai/providers/gemini/test", json={}).json()["job_id"]
    run_worker(app, settings, provider, store, lambda: job_status(app, job_id) == "succeeded")
    assert db_rows(app, "SELECT DISTINCT availability FROM ai_models") == [("unknown",)]


def test_a_generic_404_keeps_the_previous_availability(app_client, settings, provider, store):
    app, client = app_client
    configure(client)
    _set_available(app)
    provider.behaviour = "generic_404"
    job_id = start_check(client)
    run_worker(app, settings, provider, store, lambda: job_status(app, job_id) == "failed")
    assert "model check failed (configuration)" in client.get(f"/api/v1/jobs/{job_id}").json()["error"]
    assert model_row(app) == ("available", "2026-11-20T00:00:00.000000Z")
    assert ledger(app)[0][3:5] == ("failed", "configuration")  # still one ledger row, NULL usage/cost
    assert ledger(app)[0][5:12] == (None, None, None, "unavailable", None, None, "unavailable")
    assert RAW_BODY_CANARY not in everything_text(app) + client.get(f"/api/v1/jobs/{job_id}/logs").text


def test_a_missing_model_is_marked_unavailable(app_client, settings, provider, store):
    app, client = app_client
    configure(client)
    provider.behaviour = "missing"
    job_id = start_check(client)
    run_worker(app, settings, provider, store, lambda: job_status(app, job_id) == "succeeded")
    assert model_row(app)[0] == "unavailable"
    assert client.get(f"/api/v1/jobs/{job_id}").json()["result"] == {
        "model_id": FLASH, "availability": "unavailable", "reason": "not_found", "recorded": True}
    assert "reported gemini-3.8-flash as not found" in client.get(f"/api/v1/jobs/{job_id}/logs").text


def test_a_listed_model_without_text_generation_is_reported_as_such(app_client, settings, provider, store):
    app, client = app_client
    configure(client)
    provider.model_body = {"name": f"models/{FLASH}", "supportedGenerationMethods": ["embedContent"]}
    job_id = start_check(client)
    run_worker(app, settings, provider, store, lambda: job_status(app, job_id) == "succeeded")
    assert model_row(app)[0] == "unavailable"
    assert client.get(f"/api/v1/jobs/{job_id}").json()["result"] == {
        "model_id": FLASH, "availability": "unavailable", "reason": "no_text_generation", "recorded": True}
    logs = client.get(f"/api/v1/jobs/{job_id}/logs").text
    assert "exists but its metadata does not offer text generation" in logs and "not found" not in logs
    assert ledger(app)[0][3] == "succeeded" and ledger(app)[0][5:12] == (
        None, None, None, "unavailable", None, None, "unavailable")
    assert ledger(app)[0][3] == "succeeded"


def _set_available(app):
    connection = connect_raw(app.state.database.path)
    connection.execute("UPDATE ai_models SET availability='available', last_validated_at='2026-11-20T00:00:00.000000Z' "
                       "WHERE id = ?", (FLASH,))
    connection.commit()
    connection.close()


@pytest.mark.parametrize("behaviour,category,outcome", [
    ("garbage", "response_invalid", "failed"),
    ("timeout", "timeout", "timeout"),
    ("unauthorized", "authentication", "failed"),
])
def test_inconclusive_checks_leave_availability_unchanged(app_client, settings, provider, store, behaviour,
                                                          category, outcome):
    app, client = app_client
    configure(client)
    _set_available(app)
    provider.behaviour = behaviour
    job_id = start_check(client)
    run_worker(app, settings, provider, store, lambda: job_status(app, job_id) == "failed")
    job = client.get(f"/api/v1/jobs/{job_id}").json()
    assert f"model check failed ({category})" in job["error"] and job["attempts"] == 1
    assert len(provider.requests) == 1  # no retry
    assert model_row(app) == ("available", "2026-11-20T00:00:00.000000Z")
    assert ledger(app)[0][3:5] == (outcome, category)
    assert RAW_BODY_CANARY not in everything_text(app) + client.get(f"/api/v1/jobs/{job_id}/logs").text


def test_cancelling_a_check_in_flight_changes_nothing(app_client, settings, provider, store):
    app, client = app_client
    configure(client)
    provider.behaviour = "hang"
    job_id = start_check(client)

    def cancel_once_started():
        if not provider.requests:
            return False
        assert client.post(f"/api/v1/jobs/{job_id}/cancel", json={}).status_code == 200
        return job_status(app, job_id) == "cancelled"

    run_worker(app, settings, provider, store, cancel_once_started)
    assert model_row(app) == ("unknown", None)
    assert ledger(app)[0][3:5] == ("cancelled", "cancelled")


class CancellingGateway:
    """Answers "available", but only after the user has asked to cancel the job."""

    def __init__(self, queue: JobQueue) -> None:
        self.queue = queue

    async def check_model(self, reference, *, attribution, timeout_seconds):
        await asyncio.to_thread(self.queue.request_cancel, attribution.job_id)
        return ModelAvailability(model_id=reference.model_id, available=True)


def test_a_cancel_requested_before_the_write_records_nothing(app_client, settings):
    app, client = app_client
    configure(client)
    job_id = start_check(client)
    queue = JobQueue(app.state.database, lease_seconds=settings.job_lease_seconds)
    # A long heartbeat: only the handler's transactional check can stop the write.
    runner = JobRunner(queue, default_registry(settings), app.state.layout, worker_id="test-worker",
                       poll_seconds=0.01, heartbeat_seconds=30, recover_seconds=60,
                       ai_gateway=CancellingGateway(queue))

    async def main():
        stop = asyncio.Event()
        task = asyncio.create_task(runner.run(stop))
        deadline = time.monotonic() + 15
        try:
            while queue.get(job_id).status in ("queued", "running"):
                assert time.monotonic() < deadline and not task.done()
                await asyncio.sleep(0.01)
        finally:
            stop.set()
            await asyncio.wait_for(task, 10)

    asyncio.run(main())
    assert queue.get(job_id).status == "cancelled"
    assert model_row(app) == ("unknown", None)


@pytest.mark.parametrize("change", ["replace", "remove"])
def test_a_key_change_resets_availability_of_that_providers_models(app_client, settings, provider, store, change):
    app, client = app_client
    configure(client)
    client.put("/api/v1/ai/providers/openrouter", json={"enabled": True})
    connection = connect_raw(app.state.database.path)
    connection.execute("UPDATE ai_models SET availability='available', last_validated_at='2026-11-20T00:00:00.000000Z'")
    connection.commit()
    connection.close()

    if change == "replace":
        assert client.put("/api/v1/ai/providers/gemini/key", json={"api_key": KEY_2}).status_code == 200
    else:
        assert client.request("DELETE", "/api/v1/ai/providers/gemini/key", json={}).status_code == 200

    rows = dict(((row[0], row[1:]) for row in db_rows(
        app, "SELECT id, provider_id, availability, last_validated_at FROM ai_models")))
    for model_id, (provider_id, availability, validated) in rows.items():
        if provider_id == "gemini":
            assert (availability, validated) == ("unknown", None), model_id
        else:
            assert availability == "available", model_id  # other providers keep their evidence


def test_a_key_replaced_during_the_check_does_not_receive_the_old_answer(app_client, settings, provider, store):
    app, client = app_client
    configure(client)
    provider.behaviour = "hang"
    job_id = start_check(client)

    def replace_then_release():
        if provider.requests and not provider.release.is_set():
            client.put("/api/v1/ai/providers/gemini/key", json={"api_key": KEY_2})
            provider.release.set()
        return job_status(app, job_id) == "succeeded"

    run_worker(app, settings, provider, store, replace_then_release)
    assert client.get(f"/api/v1/jobs/{job_id}").json()["result"]["recorded"] is False
    assert model_row(app) == ("unknown", None)


def test_check_requests_are_validated_before_queueing(client):
    assert client.post("/api/v1/ai/models/check", json={"model_id": FLASH}).status_code == 404  # not registered
    client.put("/api/v1/ai/providers/gemini", json={"enabled": True})
    assert client.post("/api/v1/ai/models/check", json={"model_id": FLASH}).json()["detail"] == (
        "provider has no API key configured")
    client.put("/api/v1/ai/providers/gemini/key", json={"api_key": KEY})
    client.put("/api/v1/ai/providers/gemini", json={"enabled": False})
    assert client.post("/api/v1/ai/models/check", json={"model_id": FLASH}).status_code == 409
    client.put("/api/v1/ai/providers/openrouter", json={"enabled": True})
    client.put("/api/v1/ai/providers/openrouter/key", json={"api_key": KEY})
    refused = client.post("/api/v1/ai/models/check", json={"model_id": "openai/gpt-4o-mini"})
    assert refused.status_code == 409 and "not supported" in refused.json()["detail"]
    for body in ({"model_id": "../etc"}, {"model_id": FLASH, "timeout_seconds": 1}, {}):
        assert client.post("/api/v1/ai/models/check", json=body).status_code == 422
    assert client.post("/api/v1/jobs", json={"type": "ai.model_check",
                                             "payload": {"model_id": FLASH}}).status_code == 422
    assert client.post("/api/v1/ai/models/check", json={"model_id": FLASH},
                       headers={"X-Studio-Token": "wrong"}).status_code == 401


def test_a_disabled_model_cannot_be_checked(app_client):
    app, client = app_client
    configure(client)
    connection = connect_raw(app.state.database.path)
    connection.execute("UPDATE ai_models SET enabled = 0 WHERE id = ?", (FLASH,))
    connection.commit()
    connection.close()
    assert client.post("/api/v1/ai/models/check", json={"model_id": FLASH}).json()["detail"] == "the model is disabled"


def test_the_job_payload_accepts_only_a_model_and_a_bounded_timeout(app_client):
    app, _client = app_client
    registry = app.state.registry
    assert registry.validate_payload("ai.model_check", {"model_id": FLASH}) == {
        "model_id": FLASH, "timeout_seconds": 30.0}
    for payload in ({"model_id": FLASH, "api_key": KEY}, {"model_id": FLASH, "timeout_seconds": 0},
                    {"model_id": FLASH, "timeout_seconds": 121}, {"model_id": "../x"}, {}):
        with pytest.raises(Exception) as caught:
            registry.validate_payload("ai.model_check", payload)
        assert KEY not in str(caught.value)
    spec = registry.get("ai.model_check")
    assert (spec.user_startable, spec.max_attempts, spec.retry_policy.value, spec.heavy) == (False, 1, "fail", False)


def test_ledger_model_checks_require_their_purpose(app_client):
    app, _client = app_client
    attribution = UsageAttribution(purpose="provider_test", gateway_request_id=uuid4(),
                                   idempotency_key="k")
    with pytest.raises(LedgerError):
        UsageLedger(app.state.database).begin_model_check("gemini", FLASH, attribution, "attempt")


async def test_the_gateway_refuses_a_wrong_purpose_before_any_request(app_client, provider):
    app, client = app_client
    configure(client)
    attribution = UsageAttribution(purpose="script_draft", gateway_request_id=uuid4(),
                                   idempotency_key="k2")
    with pytest.raises(ProviderError) as caught:
        await app.state.ai_runtime.gateway.check_model(
            ModelReference(provider_id="gemini", model_id=FLASH), attribution=attribution, timeout_seconds=5)
    assert caught.value.category is ProviderErrorCategory.INVALID_REQUEST
    assert provider.requests == [] and ledger(app) == []


def test_no_check_is_started_automatically(app_client, settings, provider, store):
    app, client = app_client
    configure(client)
    client.put("/api/v1/ai/providers/gemini/key", json={"api_key": KEY_2})
    assert db_rows(app, "SELECT count(*) FROM jobs WHERE type = 'ai.model_check'") == [(0,)]
    assert provider.requests == []


# --------------------------------------------------------------------------- OpenRouter (Batch 8.3)
# Official OpenRouter documentation does not establish that a model can be served under the
# adapter's mandatory privacy preferences (zdr: true, data_collection: deny), so OpenRouter models
# keep availability "unknown". These tests pin that decision: no request, no ledger row, no change.


async def test_the_gateway_refuses_an_openrouter_model_check_before_any_credential_or_request(app_client, provider,
                                                                                             store):
    app, client = app_client
    configure(client, "openrouter")
    store.fail_next("get")  # would fail loudly if the gateway tried to read the credential
    attribution = UsageAttribution(purpose="model_check", gateway_request_id=uuid4(), idempotency_key="or-1")
    with pytest.raises(ProviderError) as caught:
        await app.state.ai_runtime.gateway.check_model(
            ModelReference(provider_id="openrouter", model_id="openai/gpt-4o-mini"),
            attribution=attribution, timeout_seconds=5)
    assert caught.value.category is ProviderErrorCategory.CONFIGURATION
    assert provider.requests == [] and ledger(app) == []
    assert db_rows(app, "SELECT DISTINCT availability, last_validated_at FROM ai_models "
                        "WHERE provider_id = 'openrouter'") == [("unknown", None)]
    store._fail_next.clear()


def test_openrouter_privacy_preferences_are_unchanged_by_model_checks():
    from app.ai.adapters.openrouter import PROVIDER_PREFERENCES

    assert PROVIDER_PREFERENCES == {
        "allow_fallbacks": False, "require_parameters": True, "data_collection": "deny", "zdr": True}
    assert not hasattr(OpenRouterAdapter, "check_model")


@pytest.mark.parametrize("values", [
    {"availability": "available", "reason": None},
    {"availability": "unavailable", "reason": "not_found"},
    {"availability": "unavailable", "reason": "no_text_generation"},
])
def test_model_check_result_accepts_consistent_reasons(values):
    from app.jobs.ai_jobs import ModelCheckResult

    result = ModelCheckResult(model_id=FLASH, recorded=True, **values)
    assert (result.availability, result.reason) == (values["availability"], values["reason"])


@pytest.mark.parametrize("values", [
    {"availability": "unavailable"},
    {"availability": "unavailable", "reason": None},
    {"availability": "available", "reason": "not_found"},
    {"availability": "available", "reason": "no_text_generation"},
    {"availability": "unavailable", "reason": "missing"},
])
def test_model_check_result_rejects_inconsistent_reasons(values):
    from pydantic import ValidationError

    from app.jobs.ai_jobs import ModelCheckResult

    with pytest.raises(ValidationError):
        ModelCheckResult(model_id=FLASH, recorded=True, **values)


@pytest.mark.parametrize("field, value", [
    ("reason", "not_found"),           # available + no reason -> available + not_found
    ("availability", "unavailable"),   # available -> unavailable without a reason
    ("recorded", False),
])
def test_model_check_result_rejects_assignment_after_construction(field, value):
    from pydantic import ValidationError

    from app.jobs.ai_jobs import ModelCheckResult

    result = ModelCheckResult(model_id=FLASH, availability="available", recorded=True)
    with pytest.raises(ValidationError):
        setattr(result, field, value)
    assert (result.availability, result.reason, result.recorded) == ("available", None, True)


async def test_runner_fails_a_model_check_job_whose_result_breaks_the_invariant(layout):
    """A handler that bypasses construction validation cannot produce a succeeded job."""
    from app.db.engine import Database
    from app.db.schema import ensure_database
    from app.jobs.ai_jobs import ModelCheckResult
    from app.jobs.runtime import HandlerRegistry, JobContext, JobType
    from app.jobs.states import RetryPolicy
    from app.runtime.logging_setup import SecretRedactor

    async def invalid_handler(ctx: JobContext) -> ModelCheckResult:
        valid = ModelCheckResult(model_id=FLASH, availability="available", recorded=True)
        return valid.model_copy(update={"reason": "not_found"})  # skips validation

    async def valid_handler(ctx: JobContext) -> ModelCheckResult:
        return ModelCheckResult(model_id=FLASH, availability="unavailable", reason="no_text_generation",
                                recorded=False)

    ensure_database(layout.database_path)
    database = Database(layout.database_path)
    try:
        queue = JobQueue(database, redactor=SecretRedactor([]), lease_seconds=3)
        registry = HandlerRegistry([
            JobType("t.invalid", invalid_handler, RetryPolicy.FAIL, result_model=ModelCheckResult, max_attempts=1),
            JobType("t.valid", valid_handler, RetryPolicy.FAIL, result_model=ModelCheckResult, max_attempts=1),
        ])
        bad = registry.enqueue(queue, "t.invalid")
        good = registry.enqueue(queue, "t.valid")
        runner = JobRunner(queue, registry, layout, worker_id="w1", heavy_slots=1, light_slots=2,
                           heartbeat_seconds=0.2, poll_seconds=0.05, recover_seconds=0.2)
        stop = asyncio.Event()
        task = asyncio.create_task(runner.run(stop))
        deadline = time.monotonic() + 20
        try:
            while not all(queue.get(job.id).status in ("succeeded", "failed") for job in (bad, good)):
                assert time.monotonic() < deadline, "jobs did not finish"
                await asyncio.sleep(0.05)
        finally:
            stop.set()
            await asyncio.wait_for(task, timeout=30)

        failed = queue.get(bad.id)
        assert failed.status == "failed" and failed.result_json is None
        assert "invalid ModelCheckResult" in failed.error_redacted
        succeeded = queue.get(good.id)
        assert succeeded.status == "succeeded"
        assert json.loads(succeeded.result_json) == {
            "model_id": FLASH, "availability": "unavailable", "reason": "no_text_generation", "recorded": False,
        }
    finally:
        database.dispose()


def test_models_say_whether_availability_can_be_checked(client):
    """Gemini models are checkable from metadata; OpenRouter models are not (Batch 8.3 is evidence-gated)."""
    listed = client.get("/api/v1/ai/models").json()
    assert listed and all(model["check_supported"] is (model["provider_id"] == "gemini") for model in listed)
    assert any(model["provider_id"] == "openrouter" for model in listed)
