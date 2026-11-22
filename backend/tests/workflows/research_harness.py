"""Test harness for the M3.1-C Research stage: a mock provider adapter behind the real ``ModelGateway`` and ledger, a
worker thread running the real ``JobRunner``, and builders for runs, authorizations and stage starts.

No network, no real provider, no real credential: the adapter is an in-process fake (``tests/ai/test_gateway.py``
pattern), the secret store is the in-memory fake, and the conftest ``no_real_network`` fixture stays active.
Ordering in race tests uses ``threading.Event`` barriers and real SQLite locking, never sleeps; the only waiting is
bounded polling for a database condition.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone

from pydantic import SecretStr
from sqlalchemy import select

from app.ai.contracts import FinishReason, GenerationResponse, UsageSource
from app.ai.secrets import SecretReference
from app.ai.service import create_ai_runtime
from app.db.models import AIModel, AIProvider, AIUsage, Job, WorkflowStageRun
from app.jobs.runtime import HandlerRegistry, JobRunner
from app.research.sources import SnapshotInput, SourceInput
from app.workflows.agentspec import default_registry
from app.workflows.authorizations import AuthorizationService
from app.workflows.research_stage import research_job_type
from app.workflows.runs import WorkflowService
from tests.ai.fakes import InMemorySecretStore
from tests.workflows.helpers import World, make_world

MODEL_ID = "gemini:gemini-research-test"
API_KEY_CANARY = "AIza-m31c-test-only-key-canary-71c4"
NOW = datetime(2026, 11, 22, 12, 0, tzinfo=timezone.utc)
RESEARCH_SPEC = dict(default_registry().latest("research").ref)
TERMINAL = ("succeeded", "failed", "cancelled", "needs_verification")


# --------------------------------------------------------------------------- the mock provider

class WriteTransactionTracker:
    """T-DSP-6 instrumentation: counts the application's open ``Database.write()`` transactions on one database.

    Every application write (the dispatch boundary, the ledger, the queue, persist) goes through ``Database.write``,
    so this counts exactly the transactions the stage or the worker holds open. Unlike a SQLite lock probe it is not
    disturbed by SQLite's own short internal locks, such as the checkpoint a read connection runs when it closes."""

    def __init__(self, database) -> None:
        self._original = database.write
        self._lock = threading.Lock()
        self.open = 0
        database.write = self._write  # instance attribute: shadows the method for this Database only

    @contextmanager
    def _write(self):
        with self._lock:
            self.open += 1
        try:
            with self._original() as session:
                yield session
        finally:
            with self._lock:
                self.open -= 1


def no_write_transaction_open(path) -> bool:
    """True when another connection can take SQLite's write lock right now. Only a positive control for a lock held
    by another connection: a read connection closing (WAL checkpoint) also makes it report False, so T-DSP-6 asserts
    on :class:`WriteTransactionTracker` instead."""
    connection = sqlite3.connect(path, timeout=0)
    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.rollback()
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        connection.close()


class MockAdapter:
    """Counts calls; returns fixed text, raises a fixed error, or blocks until released (``threading.Event``)."""

    provider_id = "gemini"

    def __init__(self, database_path) -> None:
        self.database_path = database_path
        self.text = "{}"
        self.error: Exception | None = None
        self.block = False
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls = 0
        self.requests = []
        #: T-DSP-6: the application's open write transactions when each request starts (set by ``make_stage``).
        self.writes: WriteTransactionTracker | None = None
        self.open_writes_at_request: list[int] = []

    async def generate(self, request, model, *, credential, timeout_seconds):
        self.calls += 1
        self.requests.append(request)
        if self.writes is not None:
            self.open_writes_at_request.append(self.writes.open)  # T-DSP-6
        self.entered.set()
        if self.block:
            await asyncio.to_thread(self.release.wait)
        if self.error is not None:
            raise self.error
        return GenerationResponse(text=self.text, provider_request_id="mock-request-1",
                                  finish_reason=FinishReason.STOP, usage_source=UsageSource.PROVIDER_REPORTED,
                                  input_tokens=1200, output_tokens=300)

    async def test_connection(self, *, credential, timeout_seconds):  # pragma: no cover - never used
        raise AssertionError("no connectivity probe in workflow tests")


class GateGateway:
    """Wraps the real gateway: optionally holds the call after the dispatch boundary and before the gateway (and so
    before its ledger insert), until ``release`` is set."""

    def __init__(self, inner) -> None:
        self.inner = inner
        self.hold = False
        self.entered = threading.Event()
        self.release = threading.Event()

    async def generate(self, request, *, attribution, timeout_seconds):
        self.entered.set()
        if self.hold:
            await asyncio.to_thread(self.release.wait)
        return await self.inner.generate(request, attribution=attribution, timeout_seconds=timeout_seconds)

    def resolve_model(self, reference):  # pragma: no cover - protocol completeness
        return self.inner.resolve_model(reference)


# --------------------------------------------------------------------------- the worker thread

class Worker:
    """The real ``JobRunner`` on its own event loop in a thread. ``stop()`` shuts it down cleanly; ``kill()`` stops
    the loop abruptly, like a dead process: no pending task resumes and nothing is cleaned up."""

    def __init__(self, world: World, registry: HandlerRegistry, gateway, *, heartbeat_seconds: float = 0.05,
                 light_slots: int = 2) -> None:
        self.runner = JobRunner(world.queue(), registry, world.layout, worker_id="worker-test",
                                light_slots=light_slots, heartbeat_seconds=heartbeat_seconds,
                                poll_seconds=0.02, recover_seconds=3600, ai_gateway=gateway)
        self.loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self._ready = threading.Event()
        self.thread = threading.Thread(target=self._main, daemon=True)

    def _main(self) -> None:
        loop = asyncio.new_event_loop()
        self.loop = loop
        asyncio.set_event_loop(loop)
        self._stop = asyncio.Event()
        self._ready.set()
        try:
            loop.run_until_complete(self.runner.run(self._stop))
        except RuntimeError:
            pass  # killed: the loop was stopped before the runner finished

    def start(self) -> Worker:
        self.thread.start()
        self._ready.wait(10)
        return self

    def stop(self) -> None:
        if self.thread.is_alive():
            self.loop.call_soon_threadsafe(self._stop.set)
            self.thread.join(30)

    def kill(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(30)


def wait_for(condition, timeout: float = 30.0, message: str = "condition not reached"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = condition()
        if value:
            return value
        time.sleep(0.01)
    raise AssertionError(message)


# --------------------------------------------------------------------------- the world

@dataclass
class Stage:
    world: World
    adapter: MockAdapter
    gateway: GateGateway
    store: InMemorySecretStore
    registry: HandlerRegistry
    workers: list[Worker] = field(default_factory=list)
    run_id: str = ""

    # services ---------------------------------------------------------------
    def workflows(self) -> WorkflowService:
        return WorkflowService(self.world.database, self.world.layout, enabled=True, queue=self.world.queue(),
                               registry=self.registry, clock=self.world.clock)

    def authorizations(self) -> AuthorizationService:
        return AuthorizationService(self.world.database, self.world.layout, enabled=True, clock=self.world.clock)

    # builders ---------------------------------------------------------------
    def add_source(self, text: str, *, content_type: str = "text/plain", title: str = "Source",
                   rights_status: str = "public_reference") -> str:
        admitted = self.world.sources().admit(self.world.project_id, SourceInput(
            kind="text", title=title, source_category="official", rights_status=rights_status),
            SnapshotInput(content_type=content_type, text=text))
        return admitted.snapshot.id

    def new_run(self, topic: str = "Leonida wildlife") -> str:
        view, _created = self.workflows().create_run(self.world.project_id, topic=topic, format="short")
        self.run_id = view.id
        return view.id

    def authorize(self, run_id: str | None = None) -> str:
        view, _disclosure = self.authorizations().create(
            run_id or self.run_id, stage="research", provider_id="gemini", model_id=MODEL_ID,
            privacy_class="cloud_acknowledged", acknowledgement_version="cloud-processing-v1")
        return view.id

    def start(self, snapshot_ids: list[str], *, authorization_id: str | None = None, run_id: str | None = None):
        run_id = run_id or self.run_id
        return self.workflows().start_stage(run_id, "research", authorization_id=authorization_id or
                                            self.authorize(run_id), agent_spec=dict(RESEARCH_SPEC),
                                            inputs={"snapshot_ids": list(snapshot_ids)})

    # running ----------------------------------------------------------------
    def worker(self, *, heartbeat_seconds: float = 0.05, light_slots: int = 2) -> Worker:
        worker = Worker(self.world, self.registry, self.gateway, heartbeat_seconds=heartbeat_seconds,
                        light_slots=light_slots).start()
        self.workers.append(worker)
        return worker

    def job(self, job_id: str) -> Job:
        with self.world.database.read() as session:
            return session.get(Job, job_id)

    def run_to_end(self, job_id: str, timeout: float = 30.0, *, heartbeat_seconds: float = 0.05,
                   light_slots: int = 2) -> Job:
        worker = self.worker(heartbeat_seconds=heartbeat_seconds, light_slots=light_slots)
        try:
            return wait_for(lambda: (job := self.job(job_id)).status in TERMINAL and job, timeout,
                            f"job {job_id} did not finish")
        finally:
            worker.stop()

    def ledger(self) -> list[AIUsage]:
        with self.world.database.read() as session:
            return list(session.scalars(select(AIUsage).order_by(AIUsage.requested_at)))

    def stage_run_row(self, public_id: str) -> WorkflowStageRun:
        with self.world.database.read() as session:
            return session.scalars(select(WorkflowStageRun).where(WorkflowStageRun.public_id == public_id)).one()

    def expire_lease_and_recover(self, job_id: str) -> None:
        """What the restart rule does when the worker died: its lease expires and recovery applies VERIFY.

        A heartbeat thread already in flight when the loop was killed may still commit once and renew the lease, so
        this repeats until recovery has applied (a stopped loop cannot schedule another heartbeat)."""
        def recovered() -> bool:
            with self.world.database.write() as session:
                session.execute(Job.__table__.update().where(Job.id == job_id, Job.status == "running")
                                .values(lease_expires_at=datetime(2000, 1, 1, tzinfo=timezone.utc)))
            self.world.queue().recover_expired()
            return self.job(job_id).status != "running"

        wait_for(recovered, message="the killed job was never recovered")

    def close(self) -> None:
        self.adapter.release.set()
        self.gateway.release.set()
        for worker in self.workers:
            if worker.thread.is_alive():
                worker.stop()
        self.world.database.dispose()


def make_stage(layout, *, prices: bool = False) -> Stage:
    world = make_world(layout)
    reference = SecretReference.new("gemini")
    with world.database.write() as session:
        session.add(AIProvider(id="gemini", enabled=1, config_json="{}", secret_ref=reference.opaque_id.hex,
                               created_at=NOW, updated_at=NOW))
        session.flush()
        session.add(AIModel(id=MODEL_ID, provider_id="gemini", provider_model_id="gemini-research-test",
                            display_name="Gemini research test", enabled=1, availability="available",
                            capabilities_json='["text_generation"]', context_limit=1_000_000,
                            max_output_tokens=65_536, metadata_source="curated",
                            input_price_nano_units_per_million=500_000 if prices else None,
                            output_price_nano_units_per_million=2_000_000 if prices else None,
                            price_currency="USD" if prices else None,
                            price_source="test-fixture" if prices else None,
                            price_effective_at=NOW if prices else None))
    store = InMemorySecretStore()
    store.put(reference, SecretStr(API_KEY_CANARY))
    adapter = MockAdapter(world.database.path)
    # The worker, the queue, the gateway's ledger and the stage all share this Database: count its write transactions.
    adapter.writes = WriteTransactionTracker(world.database)
    gateway = GateGateway(create_ai_runtime(world.database, adapters={"gemini": adapter},
                                            secret_store_factory=lambda: store).gateway)
    registry = HandlerRegistry([research_job_type(enabled=True, clock=world.clock)])
    world.enable_cloud()
    stage = Stage(world, adapter, gateway, store, registry)
    stage.new_run()
    return stage


def output_json(*, summary: str = "Trailer facts about Leonida.", claims: list[dict] | None = None,
                gaps: list[str] | None = None) -> str:
    return json.dumps({"summary": summary, "claims": claims or [], "gaps": gaps or []})


def claim(statement: str, evidence: list[dict], *, criticality: str = "high", proposed: str = "supported",
          rationale: str = "The source says so.") -> dict:
    return {"statement": statement, "criticality": criticality, "proposed_disposition": proposed,
            "rationale": rationale, "evidence": evidence}


def evidence(source_ref: str, quote: str, relation: str = "supports") -> dict:
    return {"source_ref": source_ref, "relation": relation, "quote": quote}


__all__ = ["API_KEY_CANARY", "GateGateway", "MODEL_ID", "MockAdapter", "RESEARCH_SPEC", "Stage", "Worker", "claim",
           "evidence", "make_stage", "no_write_transaction_open", "output_json", "wait_for", "WriteTransactionTracker"]
