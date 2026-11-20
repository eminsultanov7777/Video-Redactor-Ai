"""Gemini adapter contract tests. Mocked HTTP only (httpx.MockTransport): no network, no paid calls."""

from __future__ import annotations

import asyncio
import json
import logging

import httpx
import pytest
from pydantic import SecretStr

from app.ai.adapters.gemini import API_HOST, MAX_RESPONSE_BYTES, GeminiAdapter
from app.ai.catalog import GEMINI_MODELS, curated_models
from app.ai.contracts import (
    FinishReason,
    GenerationRequest,
    MessageRole,
    ModelCapabilities,
    ModelCapability,
    ModelInfo,
    ModelReference,
    PromptMessage,
    UsageSource,
)
from app.ai.errors import ProviderError, ProviderErrorCategory

KEY = "AIzaTEST-ONLY-never-paid-canary-key-7f31"
SYSTEM_CANARY = "system-prompt-canary-91ab"
PROMPT_CANARY = "user-prompt-canary-55cd"
ANSWER = "Normalized answer text."


def model(code: str = "gemini-3.5-flash-lite", *, provider_id: str = "gemini") -> ModelInfo:
    return ModelInfo(
        reference=ModelReference(provider_id=provider_id, model_id=code),
        provider_model_id=code,
        display_name="Test model",
        capabilities=ModelCapabilities(capabilities=frozenset({ModelCapability.TEXT_GENERATION})),
        context_window_tokens=1_048_576,
        max_output_tokens=65_536,
    )


def request(code: str = "gemini-3.5-flash-lite", **kwargs) -> GenerationRequest:
    return GenerationRequest(
        model=ModelReference(provider_id="gemini", model_id=code),
        messages=(
            PromptMessage(role=MessageRole.SYSTEM, content=SYSTEM_CANARY),
            PromptMessage(role=MessageRole.USER, content=PROMPT_CANARY),
            PromptMessage(role=MessageRole.ASSISTANT, content="earlier answer"),
            PromptMessage(role=MessageRole.USER, content="follow-up"),
        ),
        **kwargs,
    )


def ok_body(**overrides) -> dict:
    body = {
        "candidates": [{"content": {"role": "model", "parts": [{"text": "Normalized "}, {"text": "answer text."}]},
                        "finishReason": "STOP"}],
        "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 30, "thoughtsTokenCount": 12,
                          "cachedContentTokenCount": 40, "totalTokenCount": 162},
        "modelVersion": "gemini-3.5-flash-lite",
        "responseId": "resp-abc_123",
    }
    body.update(overrides)
    return body


class Recorder:
    """A mock transport that records every request and answers from a handler."""

    def __init__(self, handler) -> None:
        self.requests: list[httpx.Request] = []
        self.handler = handler
        self.transport = httpx.MockTransport(self._handle)

    def _handle(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        return self.handler(req)


def json_response(status: int, body, headers: dict | None = None) -> httpx.Response:
    return httpx.Response(status, content=json.dumps(body).encode(), headers={"content-type": "application/json",
                                                                               **(headers or {})})


async def generate(recorder: Recorder, req: GenerationRequest | None = None, info: ModelInfo | None = None,
                   timeout: float = 5.0):
    adapter = GeminiAdapter(transport=recorder.transport)
    return await adapter.generate(req or request(), info or model(), credential=SecretStr(KEY), timeout_seconds=timeout)


async def expect_error(recorder: Recorder, category: ProviderErrorCategory, **kwargs) -> ProviderError:
    with pytest.raises(ProviderError) as caught:
        await generate(recorder, **kwargs)
    error = caught.value
    assert error.category is category
    assert error.__cause__ is None, "raw exceptions must not be chained"
    assert error.__context__ is None or error.__suppress_context__, "raw exception context must be suppressed"
    assert_no_leak(error)
    return error


def assert_no_leak(*objects) -> None:
    for obj in objects:
        for text in (str(obj), repr(obj), json.dumps(getattr(obj, "safe_details", lambda: {})())):
            for canary in (KEY, SYSTEM_CANARY, PROMPT_CANARY, "x-goog-api-key", "generativelanguage"):
                assert canary not in text, f"{canary!r} leaked into {type(obj).__name__}"


# --------------------------------------------------------------------------- success and mapping

async def test_successful_generation_maps_request_and_normalizes_response():
    recorder = Recorder(lambda req: json_response(200, ok_body()))
    response = await generate(recorder, request(max_output_tokens=256, temperature=0.4))

    (sent,) = recorder.requests
    assert sent.method == "POST"
    assert sent.url.scheme == "https" and sent.url.host == API_HOST
    assert sent.url.path == "/v1beta/models/gemini-3.5-flash-lite:generateContent"
    assert sent.url.query == b"", "the API key must never be placed in the URL"
    assert sent.headers["x-goog-api-key"] == KEY
    assert sent.headers["content-type"] == "application/json"
    body = json.loads(sent.content)
    assert body == {
        "contents": [
            {"role": "user", "parts": [{"text": PROMPT_CANARY}]},
            {"role": "model", "parts": [{"text": "earlier answer"}]},
            {"role": "user", "parts": [{"text": "follow-up"}]},
        ],
        "systemInstruction": {"parts": [{"text": SYSTEM_CANARY}]},
        "generationConfig": {"maxOutputTokens": 256, "temperature": 0.4},
    }

    assert response.text == ANSWER
    assert response.finish_reason is FinishReason.STOP
    assert response.provider_request_id == "resp-abc_123"
    assert response.usage_source is UsageSource.PROVIDER_REPORTED
    # Output includes thinking tokens (billed as output); cached tokens are part of the prompt.
    assert (response.input_tokens, response.output_tokens, response.cached_input_tokens) == (120, 42, 40)
    assert_no_leak(response)


async def test_optional_generation_settings_are_omitted_when_unset():
    recorder = Recorder(lambda req: json_response(200, ok_body()))
    await generate(recorder, GenerationRequest(
        model=ModelReference(provider_id="gemini", model_id="gemini-3.5-flash-lite"),
        messages=(PromptMessage(role=MessageRole.USER, content="hi"),)))
    assert json.loads(recorder.requests[0].content) == {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]}


async def test_temperature_is_refused_for_models_that_silently_ignore_it():
    recorder = Recorder(lambda req: json_response(200, ok_body(modelVersion="gemini-3.8-flash")))
    await expect_error(recorder, ProviderErrorCategory.INVALID_REQUEST,
                       req=request("gemini-3.8-flash", temperature=0.5), info=model("gemini-3.8-flash"))
    assert recorder.requests == [], "the request must be refused before any network call"
    response = await generate(recorder, request("gemini-3.8-flash"), model("gemini-3.8-flash"))
    assert response.text == ANSWER


@pytest.mark.parametrize("raw, expected", [
    ("STOP", FinishReason.STOP), ("MAX_TOKENS", FinishReason.MAX_TOKENS), ("CONTINUATION", FinishReason.MAX_TOKENS),
    ("SAFETY", FinishReason.SAFETY), ("RECITATION", FinishReason.SAFETY), ("SPII", FinishReason.SAFETY),
    ("LANGUAGE", FinishReason.OTHER), ("MALFORMED_RESPONSE", FinishReason.OTHER), ("SOMETHING_NEW", FinishReason.OTHER),
])
async def test_finish_reasons_are_normalized(raw, expected):
    body = ok_body()
    body["candidates"][0]["finishReason"] = raw
    response = await generate(Recorder(lambda req: json_response(200, body)))
    assert response.finish_reason is expected


async def test_thought_parts_are_not_part_of_the_answer():
    body = ok_body()
    body["candidates"][0]["content"]["parts"] = [{"text": "secret reasoning", "thought": True}, {"text": ANSWER}]
    response = await generate(Recorder(lambda req: json_response(200, body)))
    assert response.text == ANSWER


# --------------------------------------------------------------------------- usage

async def test_missing_usage_metadata_is_unavailable_not_zero():
    body = ok_body()
    del body["usageMetadata"]
    response = await generate(Recorder(lambda req: json_response(200, body)))
    assert response.usage_source is UsageSource.UNAVAILABLE
    assert (response.input_tokens, response.output_tokens, response.cached_input_tokens) == (None, None, None)


async def test_partially_reported_usage_keeps_unknown_counts_null():
    response = await generate(Recorder(lambda req: json_response(200, ok_body(usageMetadata={"promptTokenCount": 9}))))
    assert response.usage_source is UsageSource.PROVIDER_REPORTED
    assert (response.input_tokens, response.output_tokens, response.cached_input_tokens) == (9, None, None)
    only_thoughts = await generate(Recorder(lambda req: json_response(
        200, ok_body(usageMetadata={"promptTokenCount": 9, "thoughtsTokenCount": 4}))))
    assert only_thoughts.output_tokens is None, "without a candidates count the output total is unknown"
    empty = await generate(Recorder(lambda req: json_response(200, ok_body(usageMetadata={}))))
    assert empty.usage_source is UsageSource.UNAVAILABLE


@pytest.mark.parametrize("usage", [{"promptTokenCount": -1}, {"promptTokenCount": "12"}, {"candidatesTokenCount": 1.5},
                                   {"promptTokenCount": True}, {"promptTokenCount": 5, "cachedContentTokenCount": 6},
                                   "not-an-object"])
async def test_invalid_usage_metadata_is_rejected(usage):
    await expect_error(Recorder(lambda req: json_response(200, ok_body(usageMetadata=usage))),
                       ProviderErrorCategory.RESPONSE_INVALID)


# --------------------------------------------------------------------------- provider errors

@pytest.mark.parametrize("status, body, category, retryable", [
    (401, {"error": {"code": "authentication", "message": f"bad key {KEY}"}}, ProviderErrorCategory.AUTHENTICATION, False),
    (400, {"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "API key not valid",
                     "details": [{"reason": "API_KEY_INVALID"}]}}, ProviderErrorCategory.AUTHENTICATION, False),
    (400, {"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": f"echo {PROMPT_CANARY}"}},
     ProviderErrorCategory.INVALID_REQUEST, False),
    (402, {"error": {"code": "payment_required"}}, ProviderErrorCategory.PERMISSION, False),
    (403, {"error": {"code": 403, "status": "PERMISSION_DENIED"}}, ProviderErrorCategory.PERMISSION, False),
    (404, {"error": {"code": "model_not_found"}}, ProviderErrorCategory.CONFIGURATION, False),
    (429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED"}}, ProviderErrorCategory.RATE_LIMITED, True),
    (500, {"error": {"code": 500, "status": "INTERNAL"}}, ProviderErrorCategory.PROVIDER_UNAVAILABLE, False),
    (503, {"error": {"code": 503, "status": "UNAVAILABLE"}}, ProviderErrorCategory.PROVIDER_UNAVAILABLE, True),
    (504, {"error": {"code": 504, "status": "DEADLINE_EXCEEDED"}}, ProviderErrorCategory.TIMEOUT, False),
    (418, "not json at all", ProviderErrorCategory.INVALID_REQUEST, False),
])
async def test_http_errors_map_to_safe_categories(status, body, category, retryable):
    def handler(req):
        if isinstance(body, str):
            return httpx.Response(status, content=body.encode())
        return json_response(status, body)

    error = await expect_error(Recorder(handler), category)
    assert error.retryable is retryable
    assert error.provider_id == "gemini"


@pytest.mark.parametrize("header, expected", [("30", 30.0), ("0", None), ("99999", None), ("soon", None), (None, None)])
async def test_rate_limit_retry_after_is_bounded(header, expected):
    headers = {"retry-after": header} if header is not None else {}
    error = await expect_error(Recorder(lambda req: json_response(429, {}, headers)), ProviderErrorCategory.RATE_LIMITED)
    assert error.retry_after_seconds == expected


async def test_blocked_prompt_and_safety_stop_without_text_are_refusals():
    blocked = ok_body(promptFeedback={"blockReason": "SAFETY"}, candidates=[])
    await expect_error(Recorder(lambda req: json_response(200, blocked)), ProviderErrorCategory.INVALID_REQUEST)
    safety = ok_body(candidates=[{"finishReason": "SAFETY"}])
    await expect_error(Recorder(lambda req: json_response(200, safety)), ProviderErrorCategory.INVALID_REQUEST)


# --------------------------------------------------------------------------- malformed responses

@pytest.mark.parametrize("raw", [b"{not json", b"", "ÿ".encode("latin-1"), b"[]", b"null"])
async def test_malformed_json_is_response_invalid(raw):
    await expect_error(Recorder(lambda req: httpx.Response(200, content=raw)), ProviderErrorCategory.RESPONSE_INVALID)


@pytest.mark.parametrize("body", [
    {"candidates": []},
    {"candidates": "x"},
    {"candidates": ["x"]},
    {"candidates": [{"content": "x"}]},
    {"candidates": [{"content": {"parts": "x"}}]},
    {"candidates": [{"content": {"parts": ["x"]}}]},
    {"candidates": [{"content": {"parts": [{"text": 5}]}}]},
    {"candidates": [{"content": {"parts": [{"inlineData": {}}]}, "finishReason": "STOP"}]},
])
async def test_unexpected_response_structures_are_rejected(body):
    await expect_error(Recorder(lambda req: json_response(200, body)), ProviderErrorCategory.RESPONSE_INVALID)


async def test_unsafe_provider_request_ids_are_dropped():
    response = await generate(Recorder(lambda req: json_response(200, ok_body(responseId="bad id\nwith\tspaces"))))
    assert response.provider_request_id is None


async def test_a_substituted_model_is_rejected():
    """Google documents automatic routing of retired models; a different served model must not pass silently."""
    for version in ("gemini-3.8-flash", "other-model", "models/gemini-2.5-flash"):
        await expect_error(Recorder(lambda req, v=version: json_response(200, ok_body(modelVersion=v))),
                           ProviderErrorCategory.RESPONSE_INVALID)
    for version in ("gemini-3.5-flash-lite", "models/gemini-3.5-flash-lite", "gemini-3.5-flash-lite-001"):
        response = await generate(Recorder(lambda req, v=version: json_response(200, ok_body(modelVersion=v))))
        assert response.text == ANSWER


# --------------------------------------------------------------------------- limits, redirects, retries

async def test_oversized_responses_are_rejected_by_header_and_by_stream():
    declared = Recorder(lambda req: httpx.Response(200, content=b"{}", headers={"content-length": str(MAX_RESPONSE_BYTES + 1)}))
    await expect_error(declared, ProviderErrorCategory.RESPONSE_INVALID)

    async def endless():
        chunk = b" " * 65_536
        for _ in range(MAX_RESPONSE_BYTES // len(chunk) + 2):
            yield chunk

    streamed = Recorder(lambda req: httpx.Response(200, content=endless()))
    await expect_error(streamed, ProviderErrorCategory.RESPONSE_INVALID)


@pytest.mark.parametrize("status", [301, 302, 307, 308])
async def test_redirects_are_never_followed_and_the_key_is_not_resent(status):
    recorder = Recorder(lambda req: httpx.Response(status, headers={"location": "https://evil.example/steal"}))
    await expect_error(recorder, ProviderErrorCategory.RESPONSE_INVALID)
    assert len(recorder.requests) == 1 and recorder.requests[0].url.host == API_HOST


@pytest.mark.parametrize("status", [429, 500, 503])
async def test_no_hidden_retries(status):
    recorder = Recorder(lambda req: json_response(status, {}))
    with pytest.raises(ProviderError):
        await generate(recorder)
    assert len(recorder.requests) == 1


async def test_transport_failures_are_classified_without_retry():
    def connect_fails(req):
        raise httpx.ConnectError("connection refused to a host with secret " + KEY)

    recorder = Recorder(connect_fails)
    error = await expect_error(recorder, ProviderErrorCategory.CONNECTION)
    assert error.retryable is True and len(recorder.requests) == 1

    def read_timeout(req):
        raise httpx.ReadTimeout("read timed out " + PROMPT_CANARY)

    error = await expect_error(Recorder(read_timeout), ProviderErrorCategory.TIMEOUT)
    assert error.retryable is False, "an ambiguous timeout must not be marked retryable"

    def reset(req):
        raise httpx.ReadError("connection reset")

    await expect_error(Recorder(reset), ProviderErrorCategory.CONNECTION)


async def test_the_overall_deadline_is_enforced():
    async def slow_body():
        await asyncio.sleep(10)
        yield b"{}"

    await expect_error(Recorder(lambda req: httpx.Response(200, content=slow_body())), ProviderErrorCategory.TIMEOUT,
                       timeout=0.2)


async def test_cancellation_propagates_and_closes_the_stream():
    closed = asyncio.Event()
    started = asyncio.Event()

    async def hanging_body():
        try:
            started.set()
            await asyncio.sleep(60)
            yield b"{}"
        finally:
            closed.set()

    task = asyncio.create_task(generate(Recorder(lambda req: httpx.Response(200, content=hanging_body())),
                                        timeout=30))
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.wait_for(closed.wait(), 5)


# --------------------------------------------------------------------------- input validation and leaks

@pytest.mark.parametrize("code", [None, "../secrets", "models/gemini-x", "gemini-x?key=1", "https://evil.example",
                                  "Gemini-Upper", "gemini x"])
async def test_unsafe_or_missing_model_codes_are_refused_before_any_request(code):
    info = model().model_copy(update={"provider_model_id": code})
    recorder = Recorder(lambda req: json_response(200, ok_body()))
    await expect_error(recorder, ProviderErrorCategory.CONFIGURATION, info=info)
    assert recorder.requests == []


async def test_a_model_of_another_provider_is_refused():
    recorder = Recorder(lambda req: json_response(200, ok_body()))
    await expect_error(recorder, ProviderErrorCategory.CONFIGURATION, info=model(provider_id="openrouter"))
    assert recorder.requests == []


@pytest.mark.parametrize("key", ["", "has space", "line\nbreak", "non-ascii-ключ"])
async def test_unusable_credentials_are_refused_before_any_request(key):
    recorder = Recorder(lambda req: json_response(200, ok_body()))
    adapter = GeminiAdapter(transport=recorder.transport)
    with pytest.raises(ProviderError) as caught:
        await adapter.generate(request(), model(), credential=SecretStr(key), timeout_seconds=5)
    assert caught.value.category is ProviderErrorCategory.CONFIGURATION and recorder.requests == []


@pytest.mark.parametrize("timeout", [0, -1, 601, float("nan")])
async def test_invalid_timeouts_are_refused(timeout):
    recorder = Recorder(lambda req: json_response(200, ok_body()))
    await expect_error(recorder, ProviderErrorCategory.INVALID_REQUEST, timeout=timeout)
    assert recorder.requests == []


async def test_no_credential_prompt_or_body_reaches_logs_or_errors(caplog):
    caplog.set_level(logging.DEBUG)
    secret_body = {"error": {"code": 400, "message": f"{KEY} {PROMPT_CANARY} {SYSTEM_CANARY}"}}
    await expect_error(Recorder(lambda req: json_response(400, secret_body)), ProviderErrorCategory.INVALID_REQUEST)
    await generate(Recorder(lambda req: json_response(200, ok_body())))
    for canary in (KEY, PROMPT_CANARY, SYSTEM_CANARY, ANSWER):
        assert canary not in caplog.text
    assert "GeminiAdapter()" == repr(GeminiAdapter())


# --------------------------------------------------------------------------- connectivity test

async def test_connection_uses_the_read_only_models_list_endpoint():
    recorder = Recorder(lambda req: json_response(200, {"models": [{"name": "models/gemini-3.8-flash"}]}))
    health = await GeminiAdapter(transport=recorder.transport).test_connection(credential=SecretStr(KEY),
                                                                              timeout_seconds=5)
    assert health.available and health.provider_id == "gemini"
    (sent,) = recorder.requests
    assert sent.method == "GET" and sent.url.host == API_HOST and sent.url.path == "/v1beta/models"
    assert dict(sent.url.params) == {"pageSize": "1"} and sent.headers["x-goog-api-key"] == KEY
    assert sent.content == b""


async def test_connection_failures_use_the_same_safe_categories():
    recorder = Recorder(lambda req: json_response(403, {"error": {"status": "PERMISSION_DENIED"}}))
    with pytest.raises(ProviderError) as caught:
        await GeminiAdapter(transport=recorder.transport).test_connection(credential=SecretStr(KEY), timeout_seconds=5)
    assert caught.value.category is ProviderErrorCategory.PERMISSION


# --------------------------------------------------------------------------- catalog

def test_curated_catalog_has_verified_stable_models_and_no_prices():
    assert [entry.model_id for entry in curated_models("gemini")] == ["gemini-3.8-flash", "gemini-3.5-flash-lite"]
    for entry in GEMINI_MODELS:
        info = entry.model_info()
        assert info.provider_model_id == entry.model_id and entry.stability == "stable"
        assert info.capabilities.capabilities == frozenset({ModelCapability.TEXT_GENERATION})
        assert (info.context_window_tokens, info.max_output_tokens) == (1_048_576, 65_536)
        assert entry.source_url.startswith("https://aistudio.google.com/docs/models/")
        assert not any("price" in field for field in vars(entry))
    assert all("2.5" not in entry.provider_model_id for entry in GEMINI_MODELS), "deprecated models are auto-routed"


def test_default_adapters_include_gemini_and_are_wired_into_api_and_worker():
    import inspect

    from app import main, worker
    from app.ai.service import default_adapters

    adapters = default_adapters()
    assert sorted(adapters) == ["gemini", "openrouter"] and isinstance(adapters["gemini"], GeminiAdapter)
    for module in (main, worker):
        # Production runtimes always resolve credential ownership for their own data root.
        assert ("create_ai_runtime(database, adapters=default_adapters(), data_root=layout.root)"
                in inspect.getsource(module))


async def test_the_test_suite_cannot_reach_the_real_network():
    """Guards the guarantee that no test makes a real (possibly paid) provider call."""
    adapter = GeminiAdapter()  # real transport: refused by the autouse no_real_network fixture
    with pytest.raises(AssertionError, match="real network request"):
        await adapter.generate(request(), model(), credential=SecretStr(KEY), timeout_seconds=5)


# --------------------------------------------------------------------------- through the existing gateway and ledger

async def test_gateway_runs_the_real_adapter_and_ledgers_reported_usage(layout):
    """End to end with the Batch 4 gateway, SecretStore and UsageLedger; HTTP is mocked."""
    from datetime import datetime, timezone
    from uuid import uuid4

    from sqlalchemy import select

    from app.ai.contracts import UsageAttribution
    from app.ai.secrets import SecretReference
    from app.ai.service import create_ai_runtime
    from app.db.engine import Database
    from app.db.models import AIModel, AIProvider, AIUsage
    from app.db.schema import ensure_database
    from tests.ai.fakes import InMemorySecretStore

    ensure_database(layout.database_path)
    database = Database(layout.database_path)
    now = datetime(2026, 11, 20, tzinfo=timezone.utc)
    reference = SecretReference.new("gemini")
    store = InMemorySecretStore()
    store.put(reference, SecretStr(KEY))
    with database.write() as session:
        session.add(AIProvider(id="gemini", enabled=1, config_json="{}", secret_ref=reference.opaque_id.hex,
                               created_at=now, updated_at=now))
        session.flush()
        session.add(AIModel(id="gemini-3.5-flash-lite", provider_id="gemini", provider_model_id="gemini-3.5-flash-lite",
                            display_name="Gemini 3.5 Flash-Lite", enabled=1, availability="available",
                            capabilities_json='["text_generation"]', context_limit=1_048_576,
                            max_output_tokens=65_536, metadata_source="curated"))
    recorder = Recorder(lambda req: json_response(200, ok_body()))
    gateway = create_ai_runtime(database, adapters={"gemini": GeminiAdapter(transport=recorder.transport)},
                                secret_store_factory=lambda: store).gateway
    try:
        response = await gateway.generate(
            request(), attribution=UsageAttribution(purpose="provider_test", gateway_request_id=uuid4(),
                                                    idempotency_key=f"k-{uuid4().hex}"),
            timeout_seconds=5)
        assert response.text == ANSWER and len(recorder.requests) == 1
        with database.read() as session:
            (row,) = session.scalars(select(AIUsage)).all()
        assert (row.outcome, row.usage_source, row.provider_request_id) == ("succeeded", "provider_reported", "resp-abc_123")
        assert (row.input_tokens, row.output_tokens, row.cached_input_tokens) == (120, 42, 40)
        # No price configured: cost stays unknown, never zero.
        assert (row.cost_nano_units, row.currency, row.cost_source) == (None, None, "unavailable")

        failing = Recorder(lambda req: json_response(429, {}))
        gateway = create_ai_runtime(database, adapters={"gemini": GeminiAdapter(transport=failing.transport)},
                                    secret_store_factory=lambda: store).gateway
        with pytest.raises(ProviderError) as caught:
            await gateway.generate(request(), attribution=UsageAttribution(
                purpose="provider_test", gateway_request_id=uuid4(), idempotency_key=f"k-{uuid4().hex}"),
                timeout_seconds=5)
        assert caught.value.category is ProviderErrorCategory.RATE_LIMITED and len(failing.requests) == 1
        with database.read() as session:
            rows = session.scalars(select(AIUsage).order_by(AIUsage.requested_at)).all()
        assert rows[-1].outcome == "failed" and rows[-1].error_category == "rate_limited"
        assert rows[-1].usage_source == "unavailable" and rows[-1].input_tokens is None
        dump = " | ".join(str(vars(r)) for r in rows)
        for canary in (KEY, PROMPT_CANARY, SYSTEM_CANARY, ANSWER):
            assert canary not in dump
    finally:
        database.dispose()
