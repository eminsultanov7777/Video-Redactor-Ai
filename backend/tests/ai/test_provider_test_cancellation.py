"""M2 Batch 8.1: a cancelled ``ai.provider_test`` never records a provider test result.

Deterministic: the fake gateway requests cancellation itself, synchronously, at the
exact point where the race used to open (after the probe, before the status write).
No sleeps decide the outcome, and no provider is contacted.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from app.ai.contracts import ProviderHealth
from app.ai.errors import ProviderError, ProviderErrorCategory
from app.config import Settings
from app.db.engine import Database
from app.db.models import AIProvider, utc_now
from app.db.schema import ensure_database
from app.jobs.ai_jobs import _record_status
from app.jobs.catalog import default_registry
from app.jobs.queue import JobQueue
from app.jobs.runtime import JobRunner

SECRET_REF = "a" * 32


class CancellingGateway:
    """Completes the probe, but only after the user has asked to cancel the job."""

    def __init__(self, queue: JobQueue, *, error: ProviderError | None = None) -> None:
        self.queue = queue
        self.error = error
        self.calls = 0

    async def test_provider(self, provider_id, *, attribution, timeout_seconds):
        self.calls += 1
        await asyncio.to_thread(self.queue.request_cancel, attribution.job_id)
        if self.error is not None:
            raise self.error
        return ProviderHealth(provider_id=provider_id, available=True)


@pytest.fixture
def database(layout):
    ensure_database(layout.database_path)
    value = Database(layout.database_path)
    now = utc_now()
    with value.write() as session:
        session.add(AIProvider(id="gemini", enabled=1, config_json="{}", secret_ref=SECRET_REF,
                               key_updated_at=now, created_at=now, updated_at=now))
    yield value
    value.dispose()


def provider_status(database: Database) -> tuple:
    with database.read() as session:
        row = session.get(AIProvider, "gemini")
        return row.last_test_status, row.last_tested_at, row.last_test_error_code


def run_job(database: Database, layout, gateway_factory) -> tuple[str, str | None]:
    settings = Settings(data_root=layout.root)
    registry = default_registry(settings)
    queue = JobQueue(database, lease_seconds=settings.job_lease_seconds)
    job = registry.enqueue(queue, "ai.provider_test", {"provider_id": "gemini"})
    gateway = gateway_factory(queue)
    # A long heartbeat keeps the lease keeper from noticing the cancel request first:
    # only the handler's own transactional check can stop the write.
    runner = JobRunner(queue, registry, layout, worker_id="test-worker", poll_seconds=0.01,
                       heartbeat_seconds=30, recover_seconds=60, ai_gateway=gateway)

    async def main():
        stop = asyncio.Event()
        task = asyncio.create_task(runner.run(stop))
        deadline = time.monotonic() + 15
        try:
            while queue.get(job.id).status in ("queued", "running"):
                assert time.monotonic() < deadline and not task.done()
                await asyncio.sleep(0.01)
        finally:
            stop.set()
            await asyncio.wait_for(task, 10)

    asyncio.run(main())
    finished = queue.get(job.id)
    assert gateway.calls == 1
    return finished.status, finished.error_redacted


def test_a_successful_probe_cancelled_before_the_write_records_nothing(database, layout):
    status, _error = run_job(database, layout, lambda queue: CancellingGateway(queue))
    assert status == "cancelled"
    assert provider_status(database) == (None, None, None)


def test_a_failed_probe_cancelled_before_the_write_records_nothing(database, layout):
    error = ProviderError(ProviderErrorCategory.AUTHENTICATION, provider_id="gemini")
    status, _error = run_job(database, layout, lambda queue: CancellingGateway(queue, error=error))
    assert status == "cancelled"
    assert provider_status(database) == (None, None, None)


def test_the_status_write_refuses_a_job_with_a_cancel_request(database, layout):
    queue = JobQueue(database)
    job = default_registry(Settings(data_root=layout.root)).enqueue(queue, "ai.provider_test",
                                                                     {"provider_id": "gemini"})
    assert _record_status(database, "gemini", SECRET_REF, None, job.id) == "stored"
    assert provider_status(database)[0] == "succeeded"

    queue.request_cancel(job.id)  # queued → cancelled with cancel_requested = 1
    assert _record_status(database, "gemini", SECRET_REF, "timeout", job.id) == "cancelled"
    assert provider_status(database)[0] == "succeeded"  # unchanged


def test_the_status_write_still_refuses_a_replaced_key(database, layout):
    queue = JobQueue(database)
    job = default_registry(Settings(data_root=layout.root)).enqueue(queue, "ai.provider_test",
                                                                     {"provider_id": "gemini"})
    assert _record_status(database, "gemini", "b" * 32, None, job.id) == "key_changed"
    assert _record_status(database, "gemini", None, None, job.id) == "key_changed"
    assert provider_status(database) == (None, None, None)
