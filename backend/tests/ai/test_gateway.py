from __future__ import annotations

import asyncio
import json
import threading
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select

from app.ai.contracts import (
    FinishReason,
    GenerationRequest,
    GenerationResponse,
    MessageRole,
    ModelReference,
    PromptMessage,
    UsageAttribution,
    UsageSource,
)
from app.ai.errors import ProviderError, ProviderErrorCategory
from app.ai.gateway import GatewayAccountingError
from app.projects.service import public_id_for
from app.ai.pricing import CostOverflowError, calculate_cost_nano_units
from app.ai.secrets import SecretReference
from app.ai.service import create_ai_runtime
from app.config import Settings
from app.db.engine import Database
from app.db.models import AIModel, AIProvider, AIUsage, Job, Project
from app.db.schema import ensure_database
from app.jobs.catalog import HandlerRegistry, JobType
from app.jobs.queue import JobQueue
from app.jobs.runtime import JobRunner
from app.jobs.states import RetryPolicy
from tests.ai.fakes import InMemorySecretStore

API_KEY_CANARY = "test-only-never-paid-key-84d2"
PROMPT_CANARY = "private-test-prompt-canary-0c8a"
OUTPUT_CANARY = "private-test-output-canary-23ab"
NOW = datetime(2026, 11, 20, tzinfo=timezone.utc)


class FakeAdapter:
    provider_id = "gemini"

    def __init__(self, response=None, error: Exception | None = None, wait: asyncio.Event | None = None) -> None:
        self.response = response or GenerationResponse(
            text=OUTPUT_CANARY,
            provider_request_id="provider-req-12",
            finish_reason=FinishReason.STOP,
            usage_source=UsageSource.PROVIDER_REPORTED,
            input_tokens=100,
            output_tokens=20,
            cached_input_tokens=40,
        )
        self.error = error
        self.wait = wait
        self.calls: list[tuple[GenerationRequest, str, SecretStr, float]] = []

    async def generate(self, request, model, *, credential, timeout_seconds):
        self.calls.append((request, model.provider_model_id, credential, timeout_seconds))
        if self.wait is not None:
            await self.wait.wait()
        if self.error is not None:
            raise self.error
        return self.response

    async def test_connection(self, *, credential, timeout_seconds):
        raise AssertionError("Batch 4 does not run connectivity probes")


@pytest.fixture
def database(layout):
    ensure_database(layout.database_path)
    value = Database(layout.database_path)
    yield value
    value.dispose()


@pytest.fixture
def secret_store() -> InMemorySecretStore:
    return InMemorySecretStore()


def seed_provider_model(database: Database, *, with_secret: bool = True, prices: bool = True) -> SecretReference | None:
    reference = SecretReference.new("gemini") if with_secret else None
    with database.write() as session:
        session.add(AIProvider(
            id="gemini",
            enabled=1,
            config_json="{}",
            secret_ref=reference.opaque_id.hex if reference else None,
            created_at=NOW,
            updated_at=NOW,
        ))
        session.flush()
        session.add(AIModel(
            id="gemini-fast",
            provider_id="gemini",
            provider_model_id="provider-fast-v2",
            display_name="Gemini test model",
            enabled=1,
            availability="available",
            capabilities_json='["text_generation"]',
            context_limit=16_000,
            max_output_tokens=2_000,
            metadata_source="curated",
            input_price_nano_units_per_million=500_000 if prices else None,
            output_price_nano_units_per_million=2_000_000 if prices else None,
            cached_input_price_nano_units_per_million=100_000 if prices else None,
            price_currency="USD" if prices else None,
            price_source="approved-test-fixture" if prices else None,
            price_effective_at=NOW if prices else None,
        ))
    return reference


def build_gateway(database: Database, adapter: FakeAdapter, store: InMemorySecretStore):
    return create_ai_runtime(
        database,
        adapters={"gemini": adapter},
        secret_store_factory=lambda: store,
    ).gateway


def generation_request() -> GenerationRequest:
    return GenerationRequest(
        model=ModelReference(provider_id="gemini", model_id="gemini-fast"),
        messages=(PromptMessage(role=MessageRole.USER, content=PROMPT_CANARY),),
        max_output_tokens=500,
    )


def attribution(*, key: str | None = None, job_id: str | None = None) -> UsageAttribution:
    return UsageAttribution(
        purpose="script_draft",
        gateway_request_id=uuid4(),
        idempotency_key=key or f"attempt-{uuid4().hex}",
        job_id=job_id,
        project_id="future-project" if job_id else None,
    )


def usage_rows(database: Database) -> list[AIUsage]:
    with database.read() as session:
        return list(session.scalars(select(AIUsage).order_by(AIUsage.requested_at)).all())


@pytest.mark.asyncio
async def test_success_calls_one_adapter_and_records_fixed_point_cost_without_content(database, secret_store):
    reference = seed_provider_model(database)
    assert reference is not None
    secret_store.put(reference, SecretStr(API_KEY_CANARY))
    adapter = FakeAdapter()
    gateway = build_gateway(database, adapter, secret_store)
    with database.write() as session:
        # Usage attribution references a real project (restrictive foreign key since M3.0-A).
        session.add(Project(id="future-project", public_id=public_id_for("future-project"), name="Attributed", status="active", origin="user", version=1,
                            created_at=NOW, updated_at=NOW))
        session.add(Job(
            id="job-existing-reference", type="test.ai", status="queued", retry_policy="fail", created_at=NOW,
        ))

    response = await gateway.generate(
        generation_request(), attribution=attribution(job_id="job-existing-reference"), timeout_seconds=15,
    )

    assert response.text == OUTPUT_CANARY
    assert len(adapter.calls) == 1
    _request, provider_model_id, credential, timeout = adapter.calls[0]
    assert provider_model_id == "provider-fast-v2"
    assert credential.get_secret_value() == API_KEY_CANARY
    assert timeout == 15
    row, = usage_rows(database)
    assert row.outcome == "succeeded" and row.completed_at is not None
    assert row.provider_request_id == "provider-req-12"
    assert (row.input_tokens, row.output_tokens, row.cached_input_tokens) == (100, 20, 40)
    assert row.total_tokens == 120
    assert row.usage_source == "provider_reported"
    # (60*500,000 + 40*100,000 + 20*2,000,000) / 1,000,000 = 74 nano-USD.
    assert row.cost_nano_units == 74 and row.currency == "USD" and row.cost_source == "configured_price"
    assert row.job_id == "job-existing-reference" and row.project_id == "future-project"
    assert row.purpose == "script_draft" and len(row.gateway_request_id) == 36
    assert row.price_input_nano_units_per_million == 500_000
    assert row.price_effective_at == NOW and row.price_source == "approved-test-fixture"
    rendered = repr(row) + json.dumps(
        {column.name: getattr(row, column.name) for column in AIUsage.__table__.columns}, default=str,
    )
    assert API_KEY_CANARY not in rendered and PROMPT_CANARY not in rendered and OUTPUT_CANARY not in rendered
    columns = set(AIUsage.__table__.columns.keys())
    assert not {"prompt", "completion", "api_key", "credential", "total_tokens"} & columns


@pytest.mark.asyncio
async def test_unknown_usage_or_price_remains_null_and_never_becomes_zero(database, secret_store):
    reference = seed_provider_model(database, prices=False)
    assert reference is not None
    secret_store.put(reference, SecretStr(API_KEY_CANARY))
    adapter = FakeAdapter(response=GenerationResponse(text=OUTPUT_CANARY, usage_source=UsageSource.UNAVAILABLE))
    gateway = build_gateway(database, adapter, secret_store)

    await gateway.generate(generation_request(), attribution=attribution(), timeout_seconds=5)

    row, = usage_rows(database)
    assert row.usage_source == "unavailable"
    assert row.input_tokens is None and row.output_tokens is None and row.cached_input_tokens is None
    assert row.cost_nano_units is None and row.currency is None and row.cost_source == "unavailable"
    assert row.price_input_nano_units_per_million is None and row.price_currency is None


@pytest.mark.asyncio
async def test_unknown_cached_rate_keeps_cost_null_but_preserves_reported_usage(database, secret_store):
    reference = seed_provider_model(database)
    assert reference is not None
    secret_store.put(reference, SecretStr(API_KEY_CANARY))
    with database.write() as session:
        model = session.get(AIModel, "gemini-fast")
        model.cached_input_price_nano_units_per_million = None
    gateway = build_gateway(database, FakeAdapter(), secret_store)

    await gateway.generate(generation_request(), attribution=attribution(), timeout_seconds=5)

    row, = usage_rows(database)
    assert row.usage_source == "provider_reported" and row.input_tokens == 100
    assert row.cost_nano_units is None and row.currency is None and row.cost_source == "unavailable"


@pytest.mark.asyncio
async def test_provider_error_is_normalized_and_recorded_without_raw_exception_text(database, secret_store):
    reference = seed_provider_model(database)
    assert reference is not None
    secret_store.put(reference, SecretStr(API_KEY_CANARY))
    safe_error = ProviderError(ProviderErrorCategory.TIMEOUT, provider_id="gemini")
    gateway = build_gateway(database, FakeAdapter(error=safe_error), secret_store)

    with pytest.raises(ProviderError) as raised:
        await gateway.generate(generation_request(), attribution=attribution(), timeout_seconds=5)

    assert raised.value.category is ProviderErrorCategory.TIMEOUT
    row, = usage_rows(database)
    assert row.outcome == "timeout" and row.error_category == "timeout"
    assert row.usage_source == "unavailable" and row.input_tokens is None and row.cost_nano_units is None
    assert "sk-" not in str(raised.value) and API_KEY_CANARY not in repr(raised.value)


@pytest.mark.asyncio
async def test_raw_adapter_exception_is_suppressed_and_attempt_is_unknown(database, secret_store):
    reference = seed_provider_model(database)
    assert reference is not None
    secret_store.put(reference, SecretStr(API_KEY_CANARY))
    raw = RuntimeError("raw provider body " + API_KEY_CANARY + " " + PROMPT_CANARY)
    gateway = build_gateway(database, FakeAdapter(error=raw), secret_store)

    with pytest.raises(ProviderError) as raised:
        await gateway.generate(generation_request(), attribution=attribution(), timeout_seconds=5)

    assert raised.value.category is ProviderErrorCategory.UNKNOWN
    assert API_KEY_CANARY not in str(raised.value) and PROMPT_CANARY not in repr(raised.value)
    assert raised.value.__suppress_context__ is True
    row, = usage_rows(database)
    assert row.outcome == "unknown" and row.error_category == "unknown"


@pytest.mark.asyncio
async def test_duplicate_idempotency_key_never_calls_provider_twice(database, secret_store):
    reference = seed_provider_model(database)
    assert reference is not None
    secret_store.put(reference, SecretStr(API_KEY_CANARY))
    adapter = FakeAdapter()
    gateway = build_gateway(database, adapter, secret_store)
    shared = attribution(key="same-local-attempt")

    await gateway.generate(generation_request(), attribution=shared, timeout_seconds=5)
    with pytest.raises(ProviderError) as raised:
        await gateway.generate(generation_request(), attribution=shared, timeout_seconds=5)

    assert raised.value.category is ProviderErrorCategory.INVALID_REQUEST
    assert len(adapter.calls) == 1 and len(usage_rows(database)) == 1


@pytest.mark.asyncio
async def test_concurrent_duplicate_idempotency_key_creates_one_outbound_attempt(database, secret_store):
    reference = seed_provider_model(database)
    assert reference is not None
    secret_store.put(reference, SecretStr(API_KEY_CANARY))
    adapter = FakeAdapter()
    gateway = build_gateway(database, adapter, secret_store)
    shared = attribution(key="concurrent-local-attempt")

    results = await asyncio.gather(
        gateway.generate(generation_request(), attribution=shared, timeout_seconds=5),
        gateway.generate(generation_request(), attribution=shared, timeout_seconds=5),
        return_exceptions=True,
    )

    assert sum(isinstance(result, GenerationResponse) for result in results) == 1
    errors = [result for result in results if isinstance(result, ProviderError)]
    assert len(errors) == 1 and errors[0].category is ProviderErrorCategory.INVALID_REQUEST
    assert len(adapter.calls) == 1 and len(usage_rows(database)) == 1


@pytest.mark.asyncio
async def test_missing_secret_and_unregistered_adapter_fail_before_ledger_or_network(database, secret_store):
    seed_provider_model(database, with_secret=False)
    adapter = FakeAdapter()
    gateway = build_gateway(database, adapter, secret_store)

    with pytest.raises(ProviderError) as raised:
        await gateway.generate(generation_request(), attribution=attribution(), timeout_seconds=5)

    assert raised.value.category is ProviderErrorCategory.CONFIGURATION
    assert not adapter.calls and usage_rows(database) == []


@pytest.mark.asyncio
async def test_provider_without_an_adapter_fails_without_attempt_or_fallback(database, secret_store):
    reference = seed_provider_model(database)
    assert reference is not None
    secret_store.put(reference, SecretStr(API_KEY_CANARY))
    runtime = create_ai_runtime(database, secret_store_factory=lambda: secret_store)

    with pytest.raises(ProviderError) as raised:
        await runtime.gateway.generate(generation_request(), attribution=attribution(), timeout_seconds=5)

    assert raised.value.category is ProviderErrorCategory.CONFIGURATION
    assert usage_rows(database) == []


@pytest.mark.asyncio
async def test_model_must_be_enabled_available_and_text_capable(database, secret_store):
    reference = seed_provider_model(database)
    assert reference is not None
    secret_store.put(reference, SecretStr(API_KEY_CANARY))
    with database.write() as session:
        model = session.get(AIModel, "gemini-fast")
        model.availability = "unknown"
    adapter = FakeAdapter()
    gateway = build_gateway(database, adapter, secret_store)

    with pytest.raises(ProviderError):
        await gateway.generate(generation_request(), attribution=attribution(), timeout_seconds=5)
    assert not adapter.calls and usage_rows(database) == []


@pytest.mark.asyncio
async def test_cancellation_is_terminally_recorded_and_propagated(database, secret_store):
    reference = seed_provider_model(database)
    assert reference is not None
    secret_store.put(reference, SecretStr(API_KEY_CANARY))
    entered = asyncio.Event()

    class WaitingAdapter(FakeAdapter):
        async def generate(self, request, model, *, credential, timeout_seconds):
            self.calls.append((request, model.provider_model_id, credential, timeout_seconds))
            entered.set()
            await asyncio.Event().wait()

    adapter = WaitingAdapter()
    gateway = build_gateway(database, adapter, secret_store)
    task = asyncio.create_task(gateway.generate(
        generation_request(), attribution=attribution(), timeout_seconds=30,
    ))
    await asyncio.wait_for(entered.wait(), timeout=3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    row, = usage_rows(database)
    assert row.outcome == "cancelled" and row.error_category == "cancelled"
    assert row.completed_at is not None and row.usage_source == "unavailable" and row.cost_nano_units is None


@pytest.mark.parametrize(
    ("input_tokens", "output_tokens", "cached", "input_price", "output_price", "cache_price", "expected"),
    [
        (100, 20, 40, 500_000, 2_000_000, 100_000, 74),
        (500_000, 0, 0, 1, 0, None, 1),  # exact half rounds away from zero
        (499_999, 0, 0, 1, 0, None, 0),
        (None, 10, None, 1, 1, None, None),
        (10, 10, 1, 1, 1, None, None),  # cache reported without its own rate
    ],
)
def test_fixed_point_cost_calculation_uses_integer_round_half_up(
    input_tokens, output_tokens, cached, input_price, output_price, cache_price, expected,
):
    assert calculate_cost_nano_units(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_input_tokens=cached,
        input_price_nano_units_per_million=input_price,
        output_price_nano_units_per_million=output_price,
        cached_input_price_nano_units_per_million=cache_price,
    ) == expected


def test_fixed_point_cost_calculation_rejects_values_that_do_not_fit_sqlite_integer():
    with pytest.raises(CostOverflowError):
        calculate_cost_nano_units(
            input_tokens=(1 << 63) - 1,
            output_tokens=(1 << 63) - 1,
            cached_input_tokens=0,
            input_price_nano_units_per_million=(1 << 63) - 1,
            output_price_nano_units_per_million=(1 << 63) - 1,
            cached_input_price_nano_units_per_million=None,
        )


def test_api_and_worker_import_the_same_ai_composition_and_no_provider_config_is_required(
    settings, tmp_path,
):
    from app import main, worker

    assert main.create_ai_runtime is worker.create_ai_runtime is create_ai_runtime
    client = TestClient(
        main.create_app(Settings(data_root=settings.data_root), frontend_dist=tmp_path / "no-dist"),
        base_url="http://127.0.0.1:8765",
    )
    with client:
        assert client.app.state.ai_gateway is client.app.state.ai_runtime.gateway
        assert client.app.state.ai_runtime.gateway._secret_store is None


def test_worker_starts_without_provider_configuration(settings):
    from app.worker import run as run_worker

    assert run_worker(settings, threading.Event(), max_beats=1) == 0


@pytest.mark.asyncio
async def test_worker_job_context_receives_the_shared_gateway(database, layout):
    queue = JobQueue(database)
    runtime = create_ai_runtime(database, data_root=layout.root)
    captured = []

    async def handler(context):
        captured.append(context.ai_gateway)

    registry = HandlerRegistry([JobType("test.ai_context", handler, RetryPolicy.FAIL)])
    job = registry.enqueue(queue, "test.ai_context")
    runner = JobRunner(
        queue, registry, layout, worker_id="test-worker", poll_seconds=0.01,
        heartbeat_seconds=0.05, recover_seconds=0.1, ai_gateway=runtime.gateway,
    )
    stop = asyncio.Event()
    task = asyncio.create_task(runner.run(stop))
    try:
        for _ in range(300):
            if queue.get(job.id).status == "succeeded":
                break
            await asyncio.sleep(0.01)
        assert queue.get(job.id).status == "succeeded"
        assert captured == [runtime.gateway]
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=5)


@pytest.mark.asyncio
async def test_attribution_to_an_unknown_project_fails_closed_before_any_provider_call(database, secret_store):
    reference = seed_provider_model(database)
    assert reference is not None
    secret_store.put(reference, SecretStr(API_KEY_CANARY))
    adapter = FakeAdapter()
    gateway = build_gateway(database, adapter, secret_store)
    request_attribution = attribution().model_copy(update={"project_id": "no-such-project"})
    with pytest.raises(GatewayAccountingError) as caught:
        await gateway.generate(generation_request(), attribution=request_attribution, timeout_seconds=15)
    assert adapter.calls == []  # the ledger refused the attempt, so no request was sent
    assert usage_rows(database) == []
    assert "no-such-project" not in str(caught.value)
