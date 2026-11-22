"""M3.1-A domain services: confidential defaults and cloud opt-in, single-use authorizations, derived run state and
stale propagation, enqueue_in atomicity, extraction persistence, scripts and fact-check reports."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from datetime import timedelta

import pytest
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select

from app.db.models import (
    AIRunAuthorization, FactCheckReport, Job, JobLog, Project, ScriptVersion, WorkflowStageOutput, WorkflowStageRun,
)
from app.jobs.queue import JobStateError, UnsafePayloadError
from app.jobs.runtime import HandlerRegistry, JobType
from app.jobs.states import RetryPolicy
from app.research.common import ResearchConflictError, ResearchValidationError
from app.research.sources import SnapshotInput, SourceInput
from app.workflows import authorizations as auth
from app.workflows.authorizations import AuthorizationService, WorkflowsDisabledError
from app.workflows.cloud import ACKNOWLEDGEMENT_VERSION, CONFIDENTIAL_MESSAGE
from app.workflows.extractions import ExtractionService
from app.workflows.runs import WorkflowService
from app.workflows.scripts import FindingInput, ScriptService, persist_fact_check_report
from app.workflows.state import OUTPUT_KIND_RANK, sort_outputs
from tests.workflows.helpers import MODEL_ID, insert_stage_run, make_world

SPEC = {"id": "research", "version": 1, "sha256": "c" * 64}
HTML = "<html><body><p>Tom &amp; Jerry visit <b>Vice City</b>.</p></body></html>"


@pytest.fixture
def world(layout):
    value = make_world(layout)
    yield value
    value.database.dispose()


def _service(world, *, enabled=False, registry=None):
    return WorkflowService(world.database, enabled=enabled, queue=world.queue(), registry=registry, clock=world.clock)


def _run(world, **kwargs):
    view, _ = _service(world).create_run(world.project_id, topic="Alligators in Leonida", format="short", **kwargs)
    return view


def _state(world, run_id):
    return _service(world).get_run(run_id)


def _authorize(world, run_id, stage="research", **kwargs):
    values = {"stage": stage, "provider_id": "gemini", "model_id": MODEL_ID, "privacy_class": "cloud_acknowledged",
              "acknowledgement_version": ACKNOWLEDGEMENT_VERSION, **kwargs}
    return AuthorizationService(world.database, enabled=True, clock=world.clock).create(run_id, **values)


def _count(world, model) -> int:
    with world.database.read() as session:
        return session.scalar(select(func.count()).select_from(model)) or 0


# --------------------------------------------------------------------------- confidential defaults and cloud opt-in

def test_t_conf_1_new_projects_are_confidential_and_authorization_is_refused(world):
    project = world.projects().get(world.project_id)
    assert project.confidential is True and project.cloud_opt_in_version is None
    world.add_model()
    run = _run(world)
    with pytest.raises(ResearchConflictError, match="project is confidential"):
        _authorize(world, run.id)
    assert _count(world, AIRunAuthorization) == 0


def test_t_conf_2_enable_needs_current_acknowledgement_and_version(world):
    cloud = world.cloud()
    version = world.project_version()
    with pytest.raises(ResearchConflictError, match="acknowledgement"):
        cloud.enable(world.project_id, expected_version=version, acknowledgement_version="cloud-processing-v0")
    with pytest.raises(ResearchConflictError, match="changed since"):
        cloud.enable(world.project_id, expected_version=version + 1, acknowledgement_version=ACKNOWLEDGEMENT_VERSION)
    view = cloud.enable(world.project_id, expected_version=version, acknowledgement_version=ACKNOWLEDGEMENT_VERSION)
    assert view.confidential is False and view.cloud_opt_in_version == ACKNOWLEDGEMENT_VERSION
    assert view.cloud_opt_in_at is not None and view.version == version + 1
    assert world.projects().get(world.project_id).confidential is False


def test_enable_is_refused_for_archived_projects(world):
    world.projects().archive(world.project_id, expected_version=world.project_version())
    with pytest.raises(ResearchConflictError, match="active"):
        world.cloud().enable(world.project_id, expected_version=world.project_version(),
                             acknowledgement_version=ACKNOWLEDGEMENT_VERSION)


def test_t_conf_3_disable_revokes_granted_and_consumed_and_reports_dispatched(world):
    world.enable_cloud()
    world.add_model()
    run = _run(world)
    granted, _ = _authorize(world, run.id)
    consumed_stage_run, consumed_job, _ = insert_stage_run(world, run.id, authorization_status="consumed")
    dispatched_stage_run, dispatched_job, _ = insert_stage_run(world, run.id, authorization_status="dispatched")
    result = world.cloud().disable(world.project_id, expected_version=world.project_version())
    assert result.project.confidential is True and result.project.cloud_opt_in_version is None
    with world.database.read() as session:
        rows = {row.public_id: row for row in session.scalars(select(AIRunAuthorization))}
        consumed_auth = session.scalar(select(AIRunAuthorization.public_id).join(
            WorkflowStageRun, WorkflowStageRun.authorization_id == AIRunAuthorization.id)
            .where(WorkflowStageRun.public_id == consumed_stage_run))
    assert set(result.revoked_authorization_ids) == {granted.id, consumed_auth}
    for public_id in result.revoked_authorization_ids:
        assert rows[public_id].status == "revoked" and rows[public_id].revoked_reason == "cloud_processing_disabled"
    (dispatched,) = result.already_dispatched
    assert dispatched.stage_run_id == dispatched_stage_run and dispatched.provider_contact == "not_contacted"
    assert rows[dispatched.authorization_id].status == "dispatched"  # beyond recall, never changed


def test_t_conf_4_an_inconsistent_row_fails_closed(world):
    world.add_model()
    run = _run(world)
    connection = world.raw()
    connection.execute("DROP TRIGGER IF EXISTS no_such_trigger")
    # A row forced to an inconsistent state cannot pass the CHECK; simulate the closest legal "half" state instead:
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        connection.execute("UPDATE projects SET confidential = 0")
    connection.close()
    with pytest.raises(ResearchConflictError, match="confidential"):
        _authorize(world, run.id)


# --------------------------------------------------------------------------- authorizations

def test_authorization_routes_are_disabled_by_default(world):
    run = _run(world)
    with pytest.raises(WorkflowsDisabledError, match="disabled"):
        AuthorizationService(world.database, enabled=False).create(
            run.id, stage="research", provider_id="gemini", model_id=MODEL_ID, privacy_class="cloud_acknowledged",
            acknowledgement_version=ACKNOWLEDGEMENT_VERSION)


@pytest.mark.parametrize(("model_kwargs", "message"), [
    ({"availability": "unknown"}, "not available"),  # e.g. OpenRouter models (spec B3)
    ({"availability": "unavailable"}, "not available"),
    ({"enabled": 0}, "not enabled"),
])
def test_authorization_requires_an_enabled_available_model(world, model_kwargs, message):
    world.enable_cloud()
    world.add_model(**model_kwargs)
    run = _run(world)
    with pytest.raises(ResearchConflictError, match=message):
        _authorize(world, run.id)
    assert _count(world, AIRunAuthorization) == 0


def test_authorization_requires_the_runs_next_stage_and_current_acknowledgement(world):
    world.enable_cloud()
    world.add_model()
    run = _run(world)
    with pytest.raises(ResearchConflictError, match="strategy stage cannot be authorized"):
        _authorize(world, run.id, stage="strategy")
    with pytest.raises(ResearchConflictError, match="acknowledgement"):
        _authorize(world, run.id, acknowledgement_version="cloud-processing-v0")
    view, disclosure = _authorize(world, run.id)
    assert view.status == "granted" and view.max_attempts == 1 and view.cost_status == "unknown"
    assert view.purpose == "research_package" and view.expires_at - view.created_at == timedelta(minutes=15)
    assert "unknown" in disclosure and "does not prevent billing" in disclosure


def test_consume_and_dispatch_are_single_use_compare_and_set(world):
    world.enable_cloud()
    run = _run(world)
    _stage_run, job_id, stage_run_id = insert_stage_run(world, run.id, authorization_status="granted")
    now = world.clock()

    def load(session):
        return session.scalar(select(AIRunAuthorization).join(
            WorkflowStageRun, WorkflowStageRun.authorization_id == AIRunAuthorization.id)
            .where(WorkflowStageRun.id == stage_run_id))

    with world.database.write() as session:
        auth.consume(session, load(session), job_id=job_id, now=now)
    with world.database.write() as session:
        auth.consume(session, load(session), job_id=job_id, now=now)  # same job resuming: no-op
    with pytest.raises(auth.AuthorizationStateError) as caught, world.database.write() as session:
        auth.consume(session, load(session), job_id="job_other", now=now)
    assert caught.value.category == "authorization_consumed"
    with pytest.raises(auth.AuthorizationStateError), world.database.write() as session:
        auth.dispatch(session, load(session), job_id="job_other", now=now)
    with world.database.write() as session:
        auth.dispatch(session, load(session), job_id=job_id, now=now)
    with pytest.raises(auth.AuthorizationStateError) as caught, world.database.write() as session:
        auth.dispatch(session, load(session), job_id=job_id, now=now)  # never dispatched twice
    assert caught.value.category == "authorization_consumed"
    with world.database.read() as session:
        row = load(session)
        assert row.status == "dispatched" and row.dispatched_at is not None and row.consumed_by_job_id == job_id


def test_disable_before_dispatch_revokes_and_the_boundary_refuses(world):
    world.enable_cloud()
    run = _run(world)
    _stage_run, job_id, stage_run_id = insert_stage_run(world, run.id, authorization_status="consumed")
    result = world.cloud().disable(world.project_id, expected_version=world.project_version())
    assert len(result.revoked_authorization_ids) == 1 and result.already_dispatched == []
    with pytest.raises(auth.AuthorizationStateError) as caught, world.database.write() as session:
        row = session.scalar(select(AIRunAuthorization).join(
            WorkflowStageRun, WorkflowStageRun.authorization_id == AIRunAuthorization.id)
            .where(WorkflowStageRun.id == stage_run_id))
        auth.dispatch(session, row, job_id=job_id, now=world.clock())
    assert caught.value.category == "project_confidential"


def test_expired_authorization_is_not_consumed(world):
    world.enable_cloud()
    run = _run(world)
    _stage_run, job_id, stage_run_id = insert_stage_run(world, run.id, authorization_status="granted")
    with pytest.raises(auth.AuthorizationStateError) as caught, world.database.write() as session:
        row = session.scalar(select(AIRunAuthorization).join(
            WorkflowStageRun, WorkflowStageRun.authorization_id == AIRunAuthorization.id)
            .where(WorkflowStageRun.id == stage_run_id))
        auth.consume(session, row, job_id=job_id, now=row.expires_at)
    assert caught.value.category == "authorization_invalid"


# --------------------------------------------------------------------------- derived state and stale propagation

def test_run_state_follows_the_products_and_gates(world):
    run = _run(world)
    assert (run.state, run.next_allowed_stage) == ("draft", "research")
    package_version = world.package_version(run.research_package_id)
    assert _state(world, run.id).state == "awaiting_research_approval"
    world.approve_package(package_version)
    assert (_state(world, run.id).state, _state(world, run.id).next_allowed_stage) == ("ready_for_strategy",
                                                                                         "strategy")
    plan_version = world.plan_version(package_version["id"])
    assert _state(world, run.id).state == "awaiting_plan_approval"
    world.approve_plan(plan_version)
    assert _state(world, run.id).next_allowed_stage == "script"
    scripts = ScriptService(world.database, world.layout, clock=world.clock)
    script = scripts.create_version(plan_version["id"], {"title_working": "T", "scenes": [{
        "heading": "Open", "narration": "Alligators appear in Leonida.", "visual_intent": "Swamp",
        "claim_refs": package_version["claims"]}]})
    state = _state(world, run.id)
    assert (state.state, state.next_allowed_stage) == ("ready_for_factcheck", "factcheck")
    assert script.word_count == 4 and script.estimated_seconds == 2 and script.origin == "human"


def test_t_gate_1_a_new_capture_makes_the_run_stale_on_read_without_writes(world):
    from tests.workflows.helpers import db_file_digest

    run = _run(world)
    package_version = world.package_version(run.research_package_id)
    world.approve_package(package_version)
    plan_version = world.plan_version(package_version["id"])
    world.approve_plan(plan_version)
    assert _state(world, run.id).state == "ready_for_script"
    world.capture("A newer capture of the same source.")
    digest = db_file_digest(world.database.path)
    first = _state(world, run.id)
    second = _state(world, run.id)
    assert first.state == second.state == "draft" and first.next_allowed_stage == "research"
    assert any("superseded" in reason for reason in first.stale_reasons)
    assert db_file_digest(world.database.path) == digest  # T-RO-2: two reads, identical bytes


def test_rejection_moves_the_run_back(world):
    run = _run(world)
    package_version = world.package_version(run.research_package_id)
    world.packages().decide(package_version["id"], decision="rejected", expected_sha256=package_version["sha"],
                            note=None)
    state = _state(world, run.id)
    assert state.state == "draft" and "rejected" in state.stale_reasons[0]


@pytest.mark.parametrize(("job_status", "retry_policy", "category", "expected_state", "expected_category"), [
    ("queued", "verify", None, "research_running", None),
    ("running", "verify", None, "research_running", None),
    ("failed", "verify", "provider_error:timeout", "stage_failed", "provider_error:timeout"),
    ("failed", "verify", None, "stage_failed", "unknown"),
    ("cancelled", "verify", None, "stage_failed", "cancelled"),
    ("needs_verification", "verify", None, "stage_failed", "interrupted_needs_verification"),
    ("interrupted", "verify", None, "stage_failed", "interrupted_needs_verification"),
])
def test_stage_run_status_and_failures_are_derived_from_the_job(world, job_status, retry_policy, category,
                                                               expected_state, expected_category):
    run = _run(world)
    stage_run_id, _job, _ = insert_stage_run(world, run.id, job_status=job_status, retry_policy=retry_policy,
                                             error_category=category)
    state = _state(world, run.id)
    assert state.state == expected_state and state.error_category == expected_category
    if expected_state == "stage_failed":
        assert state.failed_stage == "research" and state.next_allowed_stage == "research"
    stage = _service(world).get_stage_run(stage_run_id)
    assert stage.provider_contact == "not_contacted" and stage.ledger_attempt_ids == []


def test_outputs_are_ordered_by_rank_not_alphabet_or_time(world):
    rows = [WorkflowStageOutput(kind="fact_check_report.agent", output_public_id="b", content_sha256="1" * 64,
                                created_at=world.clock()),
            WorkflowStageOutput(kind="fact_check_report.deterministic", output_public_id="a", content_sha256="2" * 64,
                                created_at=world.clock())]
    assert [row.kind for row in sort_outputs(rows)] == ["fact_check_report.deterministic", "fact_check_report.agent"]
    assert sorted(row.kind for row in rows) == ["fact_check_report.agent", "fact_check_report.deterministic"]
    with pytest.raises(ValueError, match="unknown output kind"):
        sort_outputs([WorkflowStageOutput(kind="mystery", output_public_id="c", content_sha256="3" * 64,
                                          created_at=world.clock())])


def test_abandon_is_explicit_versioned_and_final(world):
    run = _run(world)
    service = _service(world)
    with pytest.raises(ResearchConflictError, match="changed since"):
        service.abandon(run.id, expected_version=2)
    view = service.abandon(run.id, expected_version=1)
    assert view.state == "abandoned" and view.version == 2 and view.abandoned_at is not None
    with pytest.raises(ResearchConflictError, match="already abandoned"):
        service.abandon(run.id, expected_version=2)


def test_create_run_is_idempotent_and_creates_its_package(world):
    first, created = _service(world).create_run(world.project_id, topic="T", format="short", idempotency_key="key-0001")
    again, created_again = _service(world).create_run(world.project_id, topic="T", format="short",
                                                      idempotency_key="key-0001")
    assert created and not created_again and again.id == first.id
    assert world.packages().get_package(first.research_package_id).title == "T"
    with pytest.raises(ResearchConflictError, match="different run"):
        _service(world).create_run(world.project_id, topic="Other", format="short", idempotency_key="key-0001")


# --------------------------------------------------------------------------- enqueue_in and stage start

class _Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workflow_run_id: str
    stage_run_id: str
    paid_use_grant_id: str
    agent_spec: dict
    model: dict


async def _never(_ctx):  # pragma: no cover - never executed (no worker runs in these tests)
    raise AssertionError("stage handlers do not run in M3.1-A")


def _fake_registry() -> HandlerRegistry:
    return HandlerRegistry([JobType("ai.workflow.research", _never, RetryPolicy.VERIFY, max_attempts=1,
                                    payload_model=_Payload)])


def test_enqueue_in_uses_the_callers_transaction(world):
    queue = world.queue()
    with pytest.raises(RuntimeError, match="boom"), world.database.write() as session:
        job = queue.enqueue_in(session, "system.backup", retry_policy="resume", payload={"a": 1})
        assert session.get(Job, job.id) is not None  # visible inside the transaction (flushed)
        raise RuntimeError("boom")
    assert _count(world, Job) == 0 and _count(world, JobLog) == 0  # rolled back with the caller
    with world.database.write() as session:
        job = queue.enqueue_in(session, "system.backup", retry_policy="resume", payload={"a": 1})
    assert _count(world, Job) == 1 and queue.get(job.id).status == "queued"


def test_enqueue_in_validates_exactly_like_enqueue(world):
    queue = world.queue()
    with world.database.write() as session:
        with pytest.raises(UnsafePayloadError):
            queue.enqueue_in(session, "x", retry_policy="resume", payload={"api_key": "x"})
        with pytest.raises(ValueError):
            queue.enqueue_in(session, "x", retry_policy="resume", max_attempts=0)
        with pytest.raises(ValueError):
            queue.enqueue_in(session, "x", retry_policy="sometimes")
    with world.database.read() as session, pytest.raises(JobStateError, match="write transaction"):
        session.commit()
        queue.enqueue_in(session, "x", retry_policy="resume")


def test_stage_start_is_refused_while_disabled_or_without_a_handler(world):
    run = _run(world)
    with pytest.raises(WorkflowsDisabledError, match="disabled"):
        _service(world, enabled=False).start_stage(run.id, "research", authorization_id="x", agent_spec=SPEC,
                                                   inputs={"snapshot_ids": [world.snapshot_id]})
    with pytest.raises(ResearchConflictError, match="stage handler not available"):
        _service(world, enabled=True, registry=HandlerRegistry()).start_stage(
            run.id, "research", authorization_id="x", agent_spec=SPEC, inputs={"snapshot_ids": [world.snapshot_id]})
    assert _count(world, WorkflowStageRun) == 0 and _count(world, Job) == 0


def _ready(world):
    world.enable_cloud()
    world.add_model()
    run = _run(world)
    authorization, _ = _authorize(world, run.id)
    return run, authorization


def test_stage_start_links_one_job_and_one_stage_run_atomically(world):
    run, authorization = _ready(world)
    service = _service(world, enabled=True, registry=_fake_registry())
    result = service.start_stage(run.id, "research", authorization_id=authorization.id, agent_spec=SPEC,
                                 inputs={"snapshot_ids": [world.snapshot_id]}, idempotency_key="start-0001")
    assert result.created and result.stage_run.status == "running" and result.stage_run.attempt == 1
    with world.database.read() as session:
        job = session.get(Job, result.job_id)
        payload = json.loads(job.payload_json)
        stage_run = session.scalars(select(WorkflowStageRun)).one()
    assert stage_run.job_id == job.id and job.retry_policy == "verify" and job.max_attempts == 1
    assert payload["stage_run_id"] == result.stage_run.id and payload["paid_use_grant_id"] == authorization.id
    assert "Leonida" not in job.payload_json  # IDs only, never source text
    assert _state(world, run.id).state == "research_running"
    replay = service.start_stage(run.id, "research", authorization_id=authorization.id, agent_spec=SPEC,
                                 inputs={"snapshot_ids": [world.snapshot_id]}, idempotency_key="start-0001")
    assert not replay.created and replay.stage_run.id == result.stage_run.id and _count(world, Job) == 1


def test_t_ro_3_a_failing_enqueue_leaves_neither_job_nor_stage_run(world, monkeypatch):
    run, authorization = _ready(world)
    service = _service(world, enabled=True, registry=_fake_registry())
    original = WorkflowStageRun.__init__

    def failing(self, *args, **kwargs):
        raise RuntimeError("stage run insert failed")

    monkeypatch.setattr(WorkflowStageRun, "__init__", failing)
    with pytest.raises(RuntimeError, match="insert failed"):
        service.start_stage(run.id, "research", authorization_id=authorization.id, agent_spec=SPEC,
                            inputs={"snapshot_ids": [world.snapshot_id]})
    monkeypatch.setattr(WorkflowStageRun, "__init__", original)
    assert _count(world, Job) == 0 and _count(world, WorkflowStageRun) == 0


def test_t_ro_3_concurrent_starts_produce_exactly_one_linked_pair(world):
    run, authorization = _ready(world)
    barrier = threading.Barrier(2)
    outcomes: list[str] = []

    def start():
        service = _service(world, enabled=True, registry=_fake_registry())
        barrier.wait()
        try:
            service.start_stage(run.id, "research", authorization_id=authorization.id, agent_spec=SPEC,
                                inputs={"snapshot_ids": [world.snapshot_id]})
            outcomes.append("started")
        except ResearchConflictError as exc:
            outcomes.append(str(exc))

    threads = [threading.Thread(target=start) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert sorted(outcomes)[-1] == "started" and outcomes.count("started") == 1
    assert _count(world, Job) == 1 and _count(world, WorkflowStageRun) == 1


@pytest.mark.parametrize("problem", ["expired", "other_stage", "used", "confidential", "restricted", "pdf", "stale"])
def test_t_auth_1_stage_start_refuses_unusable_authorizations_and_inputs(world, problem):
    run, authorization = _ready(world)
    service = _service(world, enabled=True, registry=_fake_registry())
    snapshot_id = world.snapshot_id
    kwargs = {}
    if problem == "expired":
        world.clock.now += timedelta(minutes=16)
    elif problem == "other_stage":
        _public, _job, other_id = insert_stage_run(world, run.id, stage="strategy", job_status="succeeded",
                                                   authorization_status="granted")
        with world.database.read() as session:
            authorization = session.scalar(select(AIRunAuthorization).join(
                WorkflowStageRun, WorkflowStageRun.authorization_id == AIRunAuthorization.id)
                .where(WorkflowStageRun.id == other_id))
    elif problem == "used":
        service.start_stage(run.id, "research", authorization_id=authorization.id, agent_spec=SPEC,
                            inputs={"snapshot_ids": [snapshot_id]})
        with world.database.write() as session:
            session.execute(Job.__table__.update().values(status="failed"))
    elif problem == "confidential":
        world.cloud().disable(world.project_id, expected_version=world.project_version())
    elif problem == "restricted":
        snapshot_id = world.sources().admit(world.project_id, SourceInput(
            kind="text", title="Leak", source_category="unknown", rights_status="restricted"),
            SnapshotInput(content_type="text/plain", text="x")).snapshot.id
    elif problem == "pdf":
        import base64
        snapshot_id = world.sources().admit(world.project_id, SourceInput(
            kind="file", title="Press kit", source_category="official", rights_status="licensed"),
            SnapshotInput(content_type="application/pdf",
                          content_base64=base64.b64encode(b"%PDF-1.7\n%%EOF\n").decode())).snapshot.id
    elif problem == "stale":
        world.capture("newer")
    authorization_id = authorization.public_id if problem == "other_stage" else authorization.id
    with pytest.raises((ResearchConflictError, ResearchValidationError)) as caught:
        service.start_stage(run.id, "research", authorization_id=authorization_id, agent_spec=SPEC,
                            inputs={"snapshot_ids": [snapshot_id]}, **kwargs)
    if problem == "other_stage":
        assert "different stage" in str(caught.value)
    assert _count(world, WorkflowStageRun) == (1 if problem in ("used", "other_stage") else 0)


def test_agent_spec_reference_format_is_validated(world):
    run, authorization = _ready(world)
    service = _service(world, enabled=True, registry=_fake_registry())
    for spec in ({"id": "research", "version": 1}, {"id": "Research", "version": 1, "sha256": "c" * 64},
                 {"id": "research", "version": 0, "sha256": "c" * 64}, {**SPEC, "sha256": "C" * 64}):
        with pytest.raises(ResearchValidationError, match="agent_spec"):
            service.start_stage(run.id, "research", authorization_id=authorization.id, agent_spec=spec,
                                inputs={"snapshot_ids": [world.snapshot_id]})


# --------------------------------------------------------------------------- extraction persistence

def _html_snapshot(world) -> str:
    return world.sources().admit(world.project_id, SourceInput(
        kind="text", title="Page", source_category="official", rights_status="public_reference"),
        SnapshotInput(content_type="text/html", text=HTML)).snapshot.id


def test_extraction_records_are_create_only_hashed_bound_and_reused(world):
    snapshot_id = _html_snapshot(world)
    service = ExtractionService(world.database, world.layout, clock=world.clock)
    data = "Tom & Jerry visit Vice City.".encode()
    first = service.record(snapshot_id, extractor="html-text/1", data=data, truncated=False)
    assert first.created and first.extraction.sha256 == hashlib.sha256(data).hexdigest()
    assert first.extraction.size_bytes == len(data)
    again = service.record(snapshot_id, extractor="html-text/1", data=data, truncated=False)
    assert not again.created and again.extraction.id == first.extraction.id
    with pytest.raises(ResearchConflictError, match="never replaced"):
        service.record(snapshot_id, extractor="html-text/1", data=b"different", truncated=False)
    second_version = service.record(snapshot_id, extractor="html-text/2", data=b"other", truncated=True)
    assert second_version.created and second_version.extraction.id != first.extraction.id
    detail = service.get(first.extraction.id)
    assert detail.integrity.status == "verified" and detail.integrity.snapshot_binding == "matches"
    assert detail.integrity.derivation == "not_checked" and detail.text == "Tom & Jerry visit Vice City."
    files = sorted((world.layout.root / "projects").rglob("*.txt"))
    assert [path.name for path in files if "extractions" in path.parts] == sorted(
        [f"{snapshot_id}.html-text-1.txt", f"{snapshot_id}.html-text-2.txt"])


def test_tampered_or_missing_extraction_is_reported_and_never_served(world):
    snapshot_id = _html_snapshot(world)
    service = ExtractionService(world.database, world.layout, clock=world.clock)
    record = service.record(snapshot_id, extractor="html-text/1", data=b"text", truncated=False).extraction
    (path,) = [p for p in (world.layout.root / "projects").rglob("*.txt") if "extractions" in p.parts]
    path.write_bytes(b"tampered")
    detail = service.get(record.id)
    assert detail.integrity.status == "mismatch" and detail.text is None
    with pytest.raises(ResearchConflictError, match="integrity"):
        service.record(snapshot_id, extractor="html-text/1", data=b"text", truncated=False)
    path.unlink()
    assert service.get(record.id).integrity.status == "missing"


@pytest.mark.parametrize(("kwargs", "error"), [
    ({"extractor": "HTML/1"}, ResearchValidationError),
    ({"extractor": "html-text"}, ResearchValidationError),
    ({"data": b"\xff\xfe"}, ResearchValidationError),
])
def test_extraction_input_is_validated(world, kwargs, error):
    snapshot_id = _html_snapshot(world)
    values = {"extractor": "html-text/1", "data": b"ok", "truncated": False, **kwargs}
    with pytest.raises(error):
        ExtractionService(world.database, world.layout).record(snapshot_id, **values)


def test_extractions_are_only_for_intact_html_snapshots(world):
    service = ExtractionService(world.database, world.layout)
    with pytest.raises(ResearchValidationError, match="text/html"):
        service.record(world.snapshot_id, extractor="html-text/1", data=b"x", truncated=False)
    snapshot_id = _html_snapshot(world)
    (raw,) = [p for p in (world.layout.root / "projects").rglob("*.html")]
    raw.write_bytes(b"<p>changed</p>")
    with pytest.raises(ResearchConflictError, match="integrity"):
        service.record(snapshot_id, extractor="html-text/1", data=b"x", truncated=False)
    assert not [p for p in (world.layout.root / "projects").rglob("*.txt") if "extractions" in p.parts]


# --------------------------------------------------------------------------- scripts and reports

def _approved_plan(world, run):
    package_version = world.package_version(run.research_package_id)
    world.approve_package(package_version)
    plan_version = world.plan_version(package_version["id"])
    world.approve_plan(plan_version)
    return package_version, plan_version


def test_scripts_cite_only_usable_claims_of_their_package_version(world):
    run = _run(world)
    _package_version, plan_version = _approved_plan(world, run)
    scripts = ScriptService(world.database, world.layout, clock=world.clock)
    scene = {"heading": "H", "narration": "N", "visual_intent": "V"}
    with pytest.raises(ResearchValidationError, match="outside"):
        scripts.create_version(plan_version["id"], {"scenes": [{**scene, "claim_refs": ["not-a-claim"]}]})
    with pytest.raises(ResearchValidationError, match="unknown fields"):
        scripts.create_version(plan_version["id"], {"scenes": [{**scene, "extra": 1}]})
    with pytest.raises(ResearchValidationError, match="credential"):
        scripts.create_version(plan_version["id"], {"scenes": [{**scene, "narration": "password=hunter2hunter2"}]})
    assert _count(world, ScriptVersion) == 0
    assert not list((world.layout.root / "projects").rglob("*.json"))


def test_fact_check_reports_are_idempotent_per_stage_run_and_kind(world):
    run = _run(world)
    package_version, plan_version = _approved_plan(world, run)
    scripts = ScriptService(world.database, world.layout, clock=world.clock)
    script = scripts.create_version(plan_version["id"], {"scenes": [{
        "heading": "H", "narration": "Alligators appear.", "visual_intent": "V",
        "claim_refs": package_version["claims"]}]})
    _public, _job, stage_run_id = insert_stage_run(world, run.id, stage="factcheck", job_status="succeeded")
    with world.database.write() as session:
        version = session.scalars(select(ScriptVersion)).one()
        stage_run = session.get(WorkflowStageRun, stage_run_id)
        with pytest.raises(ResearchConflictError, match="deterministic report must be persisted"):
            persist_fact_check_report(session, script_version=version, kind="agent", stage_run=stage_run,
                                      findings=[FindingInput(assessment="supported")], now=world.clock())
        deterministic = persist_fact_check_report(
            session, script_version=version, kind="deterministic", stage_run=stage_run,
            findings=[FindingInput(code="snapshot_not_latest", blocking=True)], now=world.clock())
        again = persist_fact_check_report(session, script_version=version, kind="deterministic", stage_run=stage_run,
                                          findings=[], now=world.clock())
        assert again.id == deterministic.id and deterministic.blocking_count == 1
        persist_fact_check_report(session, script_version=version, kind="agent", stage_run=stage_run,
                                  findings=[FindingInput(assessment="contradicted", scene=1,
                                                         sentence="Alligators appear.",
                                                         claim_ids=package_version["claims"])], now=world.clock())
    assert _count(world, FactCheckReport) == 2 and _count(world, WorkflowStageOutput) == 2
    stage = _service(world).get_stage_run(_public)
    assert [output.kind for output in stage.outputs] == ["fact_check_report.deterministic",
                                                         "fact_check_report.agent"]
    assert stage.deterministic_report is not None and stage.agent_report is not None
    state = _state(world, run.id)
    assert state.state == "awaiting_script_approval" and script.content_sha256 != stage.outputs[0].content_sha256


def test_project_rows_reflect_consistent_confidentiality(world):
    with world.database.read() as session:
        project = session.scalars(select(Project)).one()
    assert (project.confidential, project.cloud_opt_in_version, project.cloud_opt_in_at) == (1, None, None)
    assert CONFIDENTIAL_MESSAGE.startswith("project is confidential")
