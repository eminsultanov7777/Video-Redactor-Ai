"""OpenRouter adapter contract tests. Mocked HTTP only (httpx.MockTransport): no network, no paid calls."""

from __future__ import annotations

import asyncio
import json
import logging

import httpx
import pytest
from pydantic import SecretStr

from app.ai.adapters.openrouter import API_HOST, MAX_RESPONSE_BYTES, OpenRouterAdapter
from app.ai.catalog import OPENROUTER_MODELS, curated_models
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

KEY = "sk-or-v1-" + "0123456789abcdef" * 4  # test-only canary in the documented format; never valid
SYSTEM_CANARY = "or-system-prompt-canary-3e1f"
PROMPT_CANARY = "or-user-prompt-canary-7a2b"
ANSWER = "OpenRouter normalized answer."
FREE = "nvidia/nemotron-3-ultra-550b-a55b:free"
PAID = "openai/gpt-4o-mini"


def model(slug: str = PAID, *, provider_id: str = "openrouter") -> ModelInfo:
    return ModelInfo(
        reference=ModelReference(provider_id=provider_id, model_id=slug),
        provider_model_id=slug,
        display_name="Test model",
        capabilities=ModelCapabilities(capabilities=frozenset({ModelCapability.TEXT_GENERATION})),
    )


def request(slug: str = PAID, **kwargs) -> GenerationRequest:
    return GenerationRequest(
        model=ModelReference(provider_id="openrouter", model_id=slug),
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
        "id": "gen-1234567890abcdef",
        "object": "chat.completion",
        "created": 1795190000,
        "model": PAID,
        "choices": [{"index": 0, "finish_reason": "stop", "native_finish_reason": "stop",
                     "message": {"role": "assistant", "content": ANSWER}}],
        "usage": {"prompt_tokens": 210, "completion_tokens": 55, "total_tokens": 265,
                  "prompt_tokens_details": {"cached_tokens": 64},
                  "completion_tokens_details": {"reasoning_tokens": 0},
                  "cost": 0.0001234, "is_byok": False},
    }
    body.update(overrides)
    return body


class Recorder:
    def __init__(self, handler) -> None:
        self.requests: list[httpx.Request] = []
        self.handler = handler
        self.transport = httpx.MockTransport(self._handle)

    def _handle(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        return self.handler(req)


def json_response(status: int, body, headers: dict | None = None) -> httpx.Response:
    return httpx.Response(status, content=json.dumps(body).encode(),
                          headers={"content-type": "application/json", **(headers or {})})


async def generate(recorder: Recorder, req: GenerationRequest | None = None, info: ModelInfo | None = None,
                   timeout: float = 5.0):
    adapter = OpenRouterAdapter(transport=recorder.transport)
    return await adapter.generate(req or request(), info or model(), credential=SecretStr(KEY), timeout_seconds=timeout)


def assert_no_leak(*objects) -> None:
    for obj in objects:
        texts = [str(obj), repr(obj)]
        if hasattr(obj, "safe_details"):
            texts.append(json.dumps(obj.safe_details()))
        for text in texts:
            for canary in (KEY, "0123456789abcdef", SYSTEM_CANARY, PROMPT_CANARY, "Bearer", "openrouter.ai"):
                assert canary not in text, f"{canary!r} leaked into {type(obj).__name__}"


async def expect_error(recorder: Recorder, category: ProviderErrorCategory, **kwargs) -> ProviderError:
    with pytest.raises(ProviderError) as caught:
        await generate(recorder, **kwargs)
    error = caught.value
    assert error.category is category
    assert error.__cause__ is None, "raw exceptions must not be chained"
    assert error.__context__ is None or error.__suppress_context__
    assert error.provider_id == "openrouter"
    assert_no_leak(error)
    return error


# --------------------------------------------------------------------------- success and mapping

async def test_successful_generation_maps_request_and_normalizes_response():
    recorder = Recorder(lambda req: json_response(200, ok_body()))
    response = await generate(recorder, request(max_output_tokens=300, temperature=0.3))

    (sent,) = recorder.requests
    assert sent.method == "POST" and sent.url.scheme == "https" and sent.url.host == API_HOST
    assert sent.url.path == "/api/v1/chat/completions" and sent.url.query == b""
    assert sent.headers["authorization"] == f"Bearer {KEY}"
    assert "http-referer" not in sent.headers and "x-title" not in sent.headers and "x-openrouter-title" not in sent.headers
    assert json.loads(sent.content) == {
        "model": PAID,
        "messages": [
            {"role": "system", "content": SYSTEM_CANARY},
            {"role": "user", "content": PROMPT_CANARY},
            {"role": "assistant", "content": "earlier answer"},
            {"role": "user", "content": "follow-up"},
        ],
        "stream": False,
        "provider": {"allow_fallbacks": False, "require_parameters": True, "data_collection": "deny", "zdr": True},
        "max_completion_tokens": 300,
        "temperature": 0.3,
    }
    assert response.text == ANSWER and response.finish_reason is FinishReason.STOP
    assert response.provider_request_id == "gen-1234567890abcdef"
    assert response.usage_source is UsageSource.PROVIDER_REPORTED
    assert (response.input_tokens, response.output_tokens, response.cached_input_tokens) == (210, 55, 64)
    assert_no_leak(response)


async def test_no_fallback_list_route_or_optional_settings_are_sent():
    recorder = Recorder(lambda req: json_response(200, ok_body()))
    await generate(recorder, GenerationRequest(model=ModelReference(provider_id="openrouter", model_id=PAID),
                                               messages=(PromptMessage(role=MessageRole.USER, content="hi"),)))
    body = json.loads(recorder.requests[0].content)
    assert set(body) == {"model", "messages", "stream", "provider"}
    assert "models" not in body and "route" not in body


async def test_free_model_is_requested_by_its_exact_free_variant():
    recorder = Recorder(lambda req: json_response(200, ok_body(model=FREE)))
    response = await generate(recorder, request(FREE), model(FREE))
    assert json.loads(recorder.requests[0].content)["model"] == FREE and response.text == ANSWER


@pytest.mark.parametrize("kwargs", [{}, {"max_output_tokens": 10}, {"temperature": 0.0},
                                    {"max_output_tokens": 5, "temperature": 1.5}])
@pytest.mark.parametrize("slug", [PAID, FREE])
async def test_privacy_restrictions_are_always_sent(slug, kwargs):
    """data_collection=deny and zdr=true on every request, for free and paid models alike."""
    recorder = Recorder(lambda req: json_response(200, ok_body(model=slug)))
    await generate(recorder, request(slug, **kwargs), model(slug))
    provider = json.loads(recorder.requests[0].content)["provider"]
    assert provider["data_collection"] == "deny" and provider["zdr"] is True
    assert provider["allow_fallbacks"] is False and provider["require_parameters"] is True


def test_privacy_preferences_constant_cannot_drift():
    from app.ai.adapters.openrouter import PROVIDER_PREFERENCES

    assert PROVIDER_PREFERENCES == {"allow_fallbacks": False, "require_parameters": True,
                                    "data_collection": "deny", "zdr": True}


@pytest.mark.parametrize("raw, expected", [
    ("stop", FinishReason.STOP), ("length", FinishReason.MAX_TOKENS), ("content_filter", FinishReason.SAFETY),
    ("tool_calls", FinishReason.OTHER), (None, FinishReason.OTHER), ("new_value", FinishReason.OTHER),
])
async def test_finish_reasons_are_normalized(raw, expected):
    body = ok_body()
    body["choices"][0]["finish_reason"] = raw
    assert (await generate(Recorder(lambda req: json_response(200, body)))).finish_reason is expected


# --------------------------------------------------------------------------- usage

async def test_missing_usage_is_unavailable_not_zero():
    body = ok_body()
    del body["usage"]
    response = await generate(Recorder(lambda req: json_response(200, body)))
    assert response.usage_source is UsageSource.UNAVAILABLE
    assert (response.input_tokens, response.output_tokens, response.cached_input_tokens) == (None, None, None)
    empty = await generate(Recorder(lambda req: json_response(200, ok_body(usage={"cost": 0.5}))))
    assert empty.usage_source is UsageSource.UNAVAILABLE, "provider cost alone is not token usage"


async def test_partial_usage_keeps_unknown_counts_null():
    response = await generate(Recorder(lambda req: json_response(200, ok_body(usage={"prompt_tokens": 7}))))
    assert (response.usage_source, response.input_tokens, response.output_tokens, response.cached_input_tokens) == (
        UsageSource.PROVIDER_REPORTED, 7, None, None)


@pytest.mark.parametrize("usage", [{"prompt_tokens": -1}, {"prompt_tokens": "5"}, {"completion_tokens": 2.5},
                                   {"prompt_tokens": True}, {"prompt_tokens": 3, "prompt_tokens_details": {"cached_tokens": 4}},
                                   {"prompt_tokens": 3, "prompt_tokens_details": "x"}, "nope"])
async def test_invalid_usage_is_rejected(usage):
    await expect_error(Recorder(lambda req: json_response(200, ok_body(usage=usage))), ProviderErrorCategory.RESPONSE_INVALID)


# --------------------------------------------------------------------------- errors

@pytest.mark.parametrize("status, category, retryable", [
    (400, ProviderErrorCategory.INVALID_REQUEST, False),
    (401, ProviderErrorCategory.AUTHENTICATION, False),
    (402, ProviderErrorCategory.PERMISSION, False),
    (403, ProviderErrorCategory.PERMISSION, False),
    (404, ProviderErrorCategory.CONFIGURATION, False),
    (408, ProviderErrorCategory.TIMEOUT, False),
    (413, ProviderErrorCategory.INVALID_REQUEST, False),
    (422, ProviderErrorCategory.INVALID_REQUEST, False),
    (429, ProviderErrorCategory.RATE_LIMITED, True),
    (500, ProviderErrorCategory.PROVIDER_UNAVAILABLE, False),
    (502, ProviderErrorCategory.PROVIDER_UNAVAILABLE, False),
    (503, ProviderErrorCategory.PROVIDER_UNAVAILABLE, True),
    (524, ProviderErrorCategory.TIMEOUT, False),
    (529, ProviderErrorCategory.PROVIDER_UNAVAILABLE, True),
])
async def test_http_errors_map_to_safe_categories(status, category, retryable):
    body = {"error": {"code": status, "message": f"echo {KEY} {PROMPT_CANARY}", "metadata": {"raw": SYSTEM_CANARY}}}
    error = await expect_error(Recorder(lambda req: json_response(status, body)), category)
    assert error.retryable is retryable


@pytest.mark.parametrize("header, expected", [("12", 12.0), ("0", None), ("7200", None), ("later", None), (None, None)])
async def test_rate_limit_retry_after_is_bounded(header, expected):
    headers = {"retry-after": header} if header is not None else {}
    error = await expect_error(Recorder(lambda req: json_response(429, {}, headers)), ProviderErrorCategory.RATE_LIMITED)
    assert error.retry_after_seconds == expected


@pytest.mark.parametrize("error, category", [
    ({"code": 429, "message": "x"}, ProviderErrorCategory.RATE_LIMITED),
    ({"code": 502, "message": "upstream died"}, ProviderErrorCategory.PROVIDER_UNAVAILABLE),
    ({"code": "weird", "message": "x"}, ProviderErrorCategory.UNKNOWN),
    ("not an object", ProviderErrorCategory.UNKNOWN),
])
async def test_errors_inside_a_200_body_are_detected(error, category):
    await expect_error(Recorder(lambda req: json_response(200, {"id": "gen-x", "error": error})), category)
    choice_error = ok_body()
    choice_error["choices"][0] = {"finish_reason": "error", "error": error, "message": {"content": None}}
    await expect_error(Recorder(lambda req: json_response(200, choice_error)), category)


async def test_finish_reason_error_without_details_is_unknown():
    body = ok_body()
    body["choices"][0]["finish_reason"] = "error"
    await expect_error(Recorder(lambda req: json_response(200, body)), ProviderErrorCategory.UNKNOWN)


async def test_content_filter_without_text_is_a_refusal():
    body = ok_body()
    body["choices"][0] = {"finish_reason": "content_filter", "message": {"role": "assistant", "content": None}}
    await expect_error(Recorder(lambda req: json_response(200, body)), ProviderErrorCategory.INVALID_REQUEST)


# --------------------------------------------------------------------------- malformed responses

@pytest.mark.parametrize("raw", [b"{not json", b"", "ÿ".encode("latin-1"), b"[]", b"null", b"42"])
async def test_malformed_json_is_response_invalid(raw):
    await expect_error(Recorder(lambda req: httpx.Response(200, content=raw)), ProviderErrorCategory.RESPONSE_INVALID)


@pytest.mark.parametrize("body", [
    {"choices": []}, {"choices": "x"}, {"choices": ["x"]}, {"choices": [{"message": "x"}]},
    {"choices": [{"message": {"content": ""}}]}, {"choices": [{"message": {"content": None}}]},
    {"choices": [{"message": {"content": [{"type": "text", "text": "x"}]}}]},
])
async def test_unexpected_response_structures_are_rejected(body):
    await expect_error(Recorder(lambda req: json_response(200, body)), ProviderErrorCategory.RESPONSE_INVALID)


async def test_unsafe_request_ids_are_dropped():
    response = await generate(Recorder(lambda req: json_response(200, ok_body(id="gen id\nbad"))))
    assert response.provider_request_id is None


async def test_a_different_served_model_is_rejected():
    for served in ("openai/gpt-4o", "anthropic/claude-x", "openrouter/auto", "openai"):
        await expect_error(Recorder(lambda req, s=served: json_response(200, ok_body(model=s))),
                           ProviderErrorCategory.RESPONSE_INVALID)
    for served in (PAID, "openai/gpt-4o-mini-2024-07-18"):
        assert (await generate(Recorder(lambda req, s=served: json_response(200, ok_body(model=s))))).text == ANSWER
    for served in (FREE, "nvidia/nemotron-3-ultra-550b-a55b"):
        response = await generate(Recorder(lambda req, s=served: json_response(200, ok_body(model=s))), request(FREE),
                                  model(FREE))
        assert response.text == ANSWER


# --------------------------------------------------------------------------- limits, redirects, retries

async def test_oversized_responses_are_rejected():
    declared = Recorder(lambda req: httpx.Response(200, content=b"{}", headers={"content-length": str(MAX_RESPONSE_BYTES + 1)}))
    await expect_error(declared, ProviderErrorCategory.RESPONSE_INVALID)

    async def endless():
        for _ in range(MAX_RESPONSE_BYTES // 65_536 + 2):
            yield b" " * 65_536

    await expect_error(Recorder(lambda req: httpx.Response(200, content=endless())), ProviderErrorCategory.RESPONSE_INVALID)


@pytest.mark.parametrize("status", [301, 302, 307, 308])
async def test_redirects_are_never_followed(status):
    recorder = Recorder(lambda req: httpx.Response(status, headers={"location": "https://evil.example/collect"}))
    await expect_error(recorder, ProviderErrorCategory.RESPONSE_INVALID)
    assert len(recorder.requests) == 1 and recorder.requests[0].url.host == API_HOST


@pytest.mark.parametrize("status", [429, 502, 503, 529])
async def test_no_hidden_retries(status):
    recorder = Recorder(lambda req: json_response(status, {}))
    with pytest.raises(ProviderError):
        await generate(recorder)
    assert len(recorder.requests) == 1


async def test_transport_failures_are_classified():
    def refused(req):
        raise httpx.ConnectError("refused " + KEY)

    recorder = Recorder(refused)
    error = await expect_error(recorder, ProviderErrorCategory.CONNECTION)
    assert error.retryable and len(recorder.requests) == 1

    def read_timeout(req):
        raise httpx.ReadTimeout("slow " + PROMPT_CANARY)

    assert not (await expect_error(Recorder(read_timeout), ProviderErrorCategory.TIMEOUT)).retryable


async def test_the_overall_deadline_is_enforced():
    async def slow():
        await asyncio.sleep(10)
        yield b"{}"

    await expect_error(Recorder(lambda req: httpx.Response(200, content=slow())), ProviderErrorCategory.TIMEOUT,
                       timeout=0.2)


async def test_cancellation_propagates_and_closes_the_stream():
    started, closed = asyncio.Event(), asyncio.Event()

    async def hanging():
        try:
            started.set()
            await asyncio.sleep(60)
            yield b"{}"
        finally:
            closed.set()

    task = asyncio.create_task(generate(Recorder(lambda req: httpx.Response(200, content=hanging())), timeout=30))
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.wait_for(closed.wait(), 5)


# --------------------------------------------------------------------------- validation and leaks

@pytest.mark.parametrize("slug", [None, "openrouter/auto", "openrouter/free", "gpt-4o-mini", "../x/y",
                                  "https://evil.example/x", "openai/gpt-4o-mini?x=1", "OpenAI/GPT", "a/b/c",
                                  "openai/gpt-4o-mini:free:extra", "~openai/gpt"])
async def test_unsafe_or_router_model_slugs_are_refused_before_any_request(slug):
    info = model().model_copy(update={"provider_model_id": slug})
    recorder = Recorder(lambda req: json_response(200, ok_body()))
    await expect_error(recorder, ProviderErrorCategory.CONFIGURATION, info=info)
    assert recorder.requests == []


async def test_a_model_of_another_provider_is_refused():
    recorder = Recorder(lambda req: json_response(200, ok_body()))
    await expect_error(recorder, ProviderErrorCategory.CONFIGURATION, info=model(provider_id="gemini"))
    assert recorder.requests == []


@pytest.mark.parametrize("key", ["", "with space", "new\nline", "ключ"])
async def test_unusable_credentials_are_refused_before_any_request(key):
    recorder = Recorder(lambda req: json_response(200, ok_body()))
    with pytest.raises(ProviderError) as caught:
        await OpenRouterAdapter(transport=recorder.transport).generate(request(), model(), credential=SecretStr(key),
                                                                      timeout_seconds=5)
    assert caught.value.category is ProviderErrorCategory.CONFIGURATION and recorder.requests == []


@pytest.mark.parametrize("timeout", [0, -2, 601, float("nan")])
async def test_invalid_timeouts_are_refused(timeout):
    recorder = Recorder(lambda req: json_response(200, ok_body()))
    await expect_error(recorder, ProviderErrorCategory.INVALID_REQUEST, timeout=timeout)
    assert recorder.requests == []


async def test_no_credential_prompt_or_answer_reaches_logs(caplog):
    caplog.set_level(logging.DEBUG)
    leaky = {"error": {"code": 400, "message": f"{KEY} {PROMPT_CANARY} {SYSTEM_CANARY}"}}
    await expect_error(Recorder(lambda req: json_response(400, leaky)), ProviderErrorCategory.INVALID_REQUEST)
    await generate(Recorder(lambda req: json_response(200, ok_body())))
    for canary in (KEY, PROMPT_CANARY, SYSTEM_CANARY, ANSWER):
        assert canary not in caplog.text
    assert repr(OpenRouterAdapter()) == "OpenRouterAdapter()"


# --------------------------------------------------------------------------- connectivity test

async def test_connection_uses_the_key_metadata_endpoint():
    recorder = Recorder(lambda req: json_response(200, {"data": {"label": "x", "usage": 0, "is_free_tier": True}}))
    health = await OpenRouterAdapter(transport=recorder.transport).test_connection(credential=SecretStr(KEY),
                                                                                  timeout_seconds=5)
    assert health.available and health.provider_id == "openrouter"
    (sent,) = recorder.requests
    assert (sent.method, sent.url.host, sent.url.path, sent.url.query) == ("GET", API_HOST, "/api/v1/key", b"")
    assert sent.headers["authorization"] == f"Bearer {KEY}" and sent.content == b""


@pytest.mark.parametrize("status, body, category", [
    (401, {"error": {"code": 401}}, ProviderErrorCategory.AUTHENTICATION),
    (200, {"no": "data"}, ProviderErrorCategory.RESPONSE_INVALID),
])
async def test_connection_failures_use_safe_categories(status, body, category):
    recorder = Recorder(lambda req: json_response(status, body))
    with pytest.raises(ProviderError) as caught:
        await OpenRouterAdapter(transport=recorder.transport).test_connection(credential=SecretStr(KEY), timeout_seconds=5)
    assert caught.value.category is category


# --------------------------------------------------------------------------- catalog and registry

def test_curated_catalog_distinguishes_free_and_paid_without_prices():
    entries = curated_models("openrouter")
    assert [(e.model_id, e.pricing_tier) for e in entries] == [(FREE, "free"), (PAID, "paid")]
    for entry in OPENROUTER_MODELS:
        info = entry.model_info()
        assert info.provider_model_id == entry.model_id
        assert (info.context_window_tokens, info.max_output_tokens) == (None, None), "unstated limits stay unknown"
        assert not entry.provider_model_id.startswith("openrouter/")
        assert entry.source_url.startswith("https://openrouter.ai/")
        assert not any(name.endswith("price") or "price_" in name for name in vars(entry))


def test_default_registry_has_exactly_gemini_and_openrouter():
    from app.ai.service import default_adapters

    adapters = default_adapters()
    assert sorted(adapters) == ["gemini", "openrouter"] and isinstance(adapters["openrouter"], OpenRouterAdapter)


async def test_the_real_transport_is_blocked_in_tests():
    with pytest.raises(AssertionError, match="real network request"):
        await OpenRouterAdapter().generate(request(), model(), credential=SecretStr(KEY), timeout_seconds=5)


# --------------------------------------------------------------------------- gateway and ledger integration

async def test_gateway_runs_the_openrouter_adapter_and_ledgers_usage(layout):
    from datetime import datetime, timezone
    from uuid import uuid4

    from sqlalchemy import select

    from app.ai.contracts import UsageAttribution
    from app.ai.secrets import SecretReference
    from app.ai.service import create_ai_runtime, default_adapters
    from app.db.engine import Database
    from app.db.models import AIModel, AIProvider, AIUsage
    from app.db.schema import ensure_database
    from tests.ai.fakes import InMemorySecretStore

    ensure_database(layout.database_path)
    database = Database(layout.database_path)
    now = datetime(2026, 11, 21, tzinfo=timezone.utc)
    reference = SecretReference.new("openrouter")
    store = InMemorySecretStore()
    store.put(reference, SecretStr(KEY))
    with database.write() as session:
        session.add(AIProvider(id="openrouter", enabled=1, config_json="{}", secret_ref=reference.opaque_id.hex,
                               created_at=now, updated_at=now))
        session.flush()
        for slug, prices in ((PAID, True), (FREE, False)):
            session.add(AIModel(
                id=slug, provider_id="openrouter", provider_model_id=slug, display_name=slug, enabled=1,
                availability="available", capabilities_json='["text_generation"]', metadata_source="curated",
                input_price_nano_units_per_million=150_000_000 if prices else None,
                output_price_nano_units_per_million=600_000_000 if prices else None,
                cached_input_price_nano_units_per_million=75_000_000 if prices else None,
                price_currency="USD" if prices else None,
                price_source="test-fixture-not-a-real-price" if prices else None,
                price_effective_at=now if prices else None))

    def runtime(recorder: Recorder):
        adapters = default_adapters()
        adapters["openrouter"] = OpenRouterAdapter(transport=recorder.transport)
        return create_ai_runtime(database, adapters=adapters, secret_store_factory=lambda: store).gateway

    def attribution():
        return UsageAttribution(purpose="provider_test", gateway_request_id=uuid4(), idempotency_key=f"k-{uuid4().hex}")

    try:
        paid = Recorder(lambda req: json_response(200, ok_body()))
        response = await runtime(paid).generate(request(), attribution=attribution(), timeout_seconds=5)
        assert response.text == ANSWER and len(paid.requests) == 1

        free = Recorder(lambda req: json_response(200, ok_body(model=FREE)))
        await runtime(free).generate(request(FREE), attribution=attribution(), timeout_seconds=5)

        limited = Recorder(lambda req: json_response(429, {"error": {"code": 429, "message": KEY}}))
        with pytest.raises(ProviderError) as caught:
            await runtime(limited).generate(request(), attribution=attribution(), timeout_seconds=5)
        assert caught.value.category is ProviderErrorCategory.RATE_LIMITED and len(limited.requests) == 1

        with database.read() as session:
            rows = session.scalars(select(AIUsage).order_by(AIUsage.requested_at)).all()
        paid_row, free_row, limited_row = rows
        assert (paid_row.model_id, paid_row.outcome, paid_row.usage_source, paid_row.provider_request_id) == (
            PAID, "succeeded", "provider_reported", "gen-1234567890abcdef")
        assert (paid_row.input_tokens, paid_row.output_tokens, paid_row.cached_input_tokens) == (210, 55, 64)
        # Cost comes only from the configured (fixture) price via fixed-point arithmetic, never from usage.cost.
        assert paid_row.cost_source == "configured_price" and paid_row.currency == "USD"
        expected = ((210 - 64) * 150_000_000 + 64 * 75_000_000 + 55 * 600_000_000 + 500_000) // 1_000_000
        assert paid_row.cost_nano_units == expected
        # Free model without a configured price: cost unknown, never assumed zero.
        assert (free_row.cost_nano_units, free_row.currency, free_row.cost_source) == (None, None, "unavailable")
        assert (limited_row.outcome, limited_row.error_category, limited_row.usage_source) == (
            "failed", "rate_limited", "unavailable")
        dump = " | ".join(str(vars(row)) for row in rows)
        for canary in (KEY, PROMPT_CANARY, SYSTEM_CANARY, ANSWER):
            assert canary not in dump
    finally:
        database.dispose()
