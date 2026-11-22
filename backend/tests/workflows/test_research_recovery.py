"""M3.1-C restart recovery, cancellation and the race-safe dispatch boundary for the Research stage.

T-RST-1, T-RST-2, T-CAN-1, T-DSP-1 … T-DSP-5. Ordering uses ``threading.Event`` barriers and real SQLite
``BEGIN IMMEDIATE`` locking, never sleeps. A "killed" worker is an event loop stopped abruptly: no pending task
resumes and nothing is cleaned up, as when the process dies; the restart rule then applies VERIFY.
"""

from __future__ import annotations

import json
import random
import threading
import uuid

import pytest
from sqlalchemy import func, select

from app.db.models import (
    AIRunAuthorization, Job, Project, ResearchPackageVersion, WorkflowRun, WorkflowStageOutput, WorkflowStageRun,
)
from app.jobs.queue import JobQueue
from app.workflows import stages
from app.workflows.agentspec import default_registry
from app.workflows.cloud import CloudProcessingService
from app.workflows.research_stage import ResearchStage
from app.workflows.stages import StageFailed, StagePayload, StageRunContext, dispatch_boundary, load_stage_run
from app.ai.contracts import ModelReference
from tests.workflows.helpers import insert_stage_run
from tests.workflows.research_harness import MODEL_ID, claim, evidence, make_stage, output_json, wait_for

TEXT = "Rockstar confirmed alligators in Leonida."


@pytest.fixture
def stage(layout):
    value = make_stage(layout)
    yield value
    value.close()


def _authorization(stage, started) -> AIRunAuthorization:
    with stage.world.database.read() as session:
        return session.get(AIRunAuthorization, stage.stage_run_row(started.stage_run.id).authorization_id)


def _count(stage, model) -> int:
    with stage.world.database.read() as session:
        return session.scalar(select(func.count()).select_from(model))


def _no_claim_after_restart(stage) -> None:
    """A restarted worker finds nothing to run: VERIFY jobs are never re-claimed."""
    assert stage.world.queue().claim("worker-restarted", types=["ai.workflow.research"]) is None


def _context(stage, started) -> StageRunContext:
    with stage.world.database.read() as session:
        payload = StagePayload.model_validate(json.loads(session.get(Job, started.job_id).payload_json))
    return load_stage_run(stage.world.database, started.job_id, payload, "research", default_registry())


class Hold:
    """Wraps a blocking stage function so it waits (in its worker thread) until released."""

    def __init__(self, function) -> None:
        self.function = function
        self.entered = threading.Event()
        self.release = threading.Event()

    def __call__(self, *args, **kwargs):
        self.entered.set()
        assert self.release.wait(30), "hold was never released"
        return self.function(*args, **kwargs)


# --------------------------------------------------------------------------- restart (T-RST, T-DSP-4/5)

def test_t_rst_1_and_t_dsp_5_a_worker_killed_during_generate_needs_verification(stage):
    stage.adapter.block = True
    started = stage.start([stage.add_source(TEXT)])
    worker = stage.worker()
    assert stage.adapter.entered.wait(30)
    worker.kill()
    stage.expire_lease_and_recover(started.job_id)
    assert stage.job(started.job_id).status == "needs_verification"
    _no_claim_after_restart(stage)
    restarted = stage.worker()  # a fresh worker runs, and still nothing is called again
    restarted.stop()
    assert stage.adapter.calls == 1 and [row.outcome for row in stage.ledger()] in (["started"], ["unknown"])
    view = stage.workflows().get_stage_run(started.stage_run.id)
    assert view.status == "needs_verification" and view.error_category == "interrupted_needs_verification"
    assert view.provider_contact == "possibly_contacted" and view.authorization.status == "dispatched"
    run = stage.workflows().get_run(stage.run_id)
    assert run.state == "stage_failed" and run.error_category == "interrupted_needs_verification"
    assert _count(stage, ResearchPackageVersion) == 0


def test_t_dsp_4_killed_after_the_boundary_before_the_ledger_contacts_nobody(stage):
    stage.gateway.hold = True
    started = stage.start([stage.add_source(TEXT)])
    worker = stage.worker()
    assert stage.gateway.entered.wait(30)
    assert _authorization(stage, started).status == "dispatched"
    worker.kill()
    stage.expire_lease_and_recover(started.job_id)
    assert stage.job(started.job_id).status == "needs_verification"
    _no_claim_after_restart(stage)
    assert stage.adapter.calls == 0 and stage.ledger() == []
    with pytest.raises(StageFailed) as refused:  # a forced re-entry of phase A is refused
        dispatch_boundary(stage.world.database, _context(stage, started), enabled=True, now=stage.world.clock())
    assert refused.value.category == "authorization_consumed"
    view = stage.workflows().get_stage_run(started.stage_run.id)
    assert view.provider_contact == "not_contacted" and view.authorization.status == "dispatched"
    assert view.error_category == "interrupted_needs_verification" and stage.adapter.calls == 0


def test_t_rst_2_a_crash_after_the_persist_commit_keeps_one_record(stage, monkeypatch):
    hold = Hold(stages.stage_outputs)  # runs right after 5-persist has committed
    monkeypatch.setattr(stages, "stage_outputs", hold)
    stage.adapter.text = output_json(claims=[claim("Alligators.", [evidence("S1", "alligators in Leonida")])])
    started = stage.start([stage.add_source(TEXT)])
    worker = stage.worker()
    assert hold.entered.wait(30)
    worker.kill()
    stage.expire_lease_and_recover(started.job_id)
    assert stage.job(started.job_id).status == "needs_verification"
    assert _count(stage, ResearchPackageVersion) == 1 and _count(stage, WorkflowStageOutput) == 1
    run = stage.workflows().get_run(stage.run_id)
    assert run.state == "awaiting_research_approval"
    assert run.warnings == ["the research job did not finish cleanly (needs_verification)"]
    view = stage.workflows().get_stage_run(started.stage_run.id)
    assert [item.kind for item in view.outputs] == ["research_package_version"]

    # Re-entering 5-persist (a recovery that ran it again) returns the existing record; nothing is duplicated.
    context = _context(stage, started)
    output = json.loads(stage.world.layout.resolve_inside(f"{context.artifact_directory}/output.json")
                        .read_text(encoding="utf-8"))
    stages.persist(stage.world.database, stage.world.layout, context, ResearchStage(clock=stage.world.clock),
                   output, now=stage.world.clock(), id_factory=lambda: str(uuid.uuid4()))
    with stage.world.database.write() as session:  # and the definition's own persist is idempotent too
        produced = ResearchStage().persist(session, stage.world.layout, context, output, stage.world.clock())
    assert [item.public_id for item in produced] == [view.outputs[0].id]
    assert _count(stage, ResearchPackageVersion) == 1 and _count(stage, WorkflowStageOutput) == 1


# --------------------------------------------------------------------------- cancellation (T-CAN-1)

def test_t_can_1_cancel_before_the_boundary_sends_nothing(stage, monkeypatch):
    hold = Hold(stages.dispatch_boundary)
    monkeypatch.setattr(stages, "dispatch_boundary", hold)
    started = stage.start([stage.add_source(TEXT)])
    worker = stage.worker()
    try:
        assert hold.entered.wait(30)
        assert _authorization(stage, started).status == "consumed"
        stage.world.queue().request_cancel(started.job_id)
        hold.release.set()
        wait_for(lambda: stage.job(started.job_id).status == "cancelled")
    finally:
        worker.stop()
    assert stage.adapter.calls == 0 and stage.ledger() == []
    authorization = _authorization(stage, started)
    assert authorization.status == "consumed"  # used up: only this job could ever have dispatched it
    view = stage.workflows().get_stage_run(started.stage_run.id)
    assert view.status == "cancelled" and view.provider_contact == "not_contacted"
    from app.research.common import ResearchConflictError

    stage.new_run("Retry")
    with pytest.raises(ResearchConflictError):
        stage.start([stage.add_source("Other.")], authorization_id=authorization.public_id)


def test_t_can_1_cancel_during_generate_records_cancelled_and_persists_nothing(stage):
    stage.adapter.block = True
    started = stage.start([stage.add_source(TEXT)])
    worker = stage.worker()
    try:
        assert stage.adapter.entered.wait(30)
        stage.world.queue().request_cancel(started.job_id)
        wait_for(lambda: stage.job(started.job_id).status == "cancelled")
    finally:
        worker.stop()
    assert stage.adapter.calls == 1 and [row.outcome for row in stage.ledger()] == ["cancelled"]
    assert _count(stage, ResearchPackageVersion) == 0 and _count(stage, WorkflowStageOutput) == 0
    view = stage.workflows().get_stage_run(started.stage_run.id)
    assert view.status == "cancelled" and view.provider_contact == "possibly_contacted"


def test_t_can_1_cancel_during_persist_completes_the_record_first(stage, monkeypatch):
    hold = Hold(stages.persist)
    monkeypatch.setattr(stages, "persist", hold)
    stage.adapter.text = output_json()
    started = stage.start([stage.add_source(TEXT)])
    worker = stage.worker()
    try:
        assert hold.entered.wait(30)
        stage.world.queue().request_cancel(started.job_id)
        # Release only once the worker's lease keeper has seen the cancel (the deferred stop is then pending).
        wait_for(lambda: any(item.state.cancel_requested for item in list(worker.runner._running.values())))
        hold.release.set()
        wait_for(lambda: stage.job(started.job_id).status == "cancelled")
    finally:
        worker.stop()
    assert _count(stage, ResearchPackageVersion) == 1 and _count(stage, WorkflowStageOutput) == 1
    view = stage.workflows().get_stage_run(started.stage_run.id)
    assert view.status == "cancelled" and [item.kind for item in view.outputs] == ["research_package_version"]


# --------------------------------------------------------------------------- the dispatch boundary (T-DSP)

def _disable(stage):
    return stage.world.cloud().disable(stage.world.project_id, expected_version=stage.world.project_version())


def test_t_dsp_1_disable_before_the_boundary_wins(stage, monkeypatch):
    hold = Hold(stages.dispatch_boundary)
    monkeypatch.setattr(stages, "dispatch_boundary", hold)
    started = stage.start([stage.add_source(TEXT)])
    worker = stage.worker()
    try:
        assert hold.entered.wait(30)
        assert _authorization(stage, started).status == "consumed"
        result = _disable(stage)
        hold.release.set()
        wait_for(lambda: stage.job(started.job_id).status == "failed")
    finally:
        worker.stop()
    authorization = _authorization(stage, started)
    assert result.revoked_authorization_ids == [authorization.public_id] and result.already_dispatched == []
    assert authorization.status == "revoked" and authorization.revoked_reason == "cloud_processing_disabled"
    assert stage.adapter.calls == 0 and stage.ledger() == []
    view = stage.workflows().get_stage_run(started.stage_run.id)
    assert view.error_category == "project_confidential" and view.provider_contact == "not_contacted"


def test_t_dsp_2_the_boundary_before_the_disable_wins(stage):
    stage.gateway.hold = True
    stage.adapter.text = output_json()
    started = stage.start([stage.add_source(TEXT)])
    worker = stage.worker()
    try:
        assert stage.gateway.entered.wait(30)
        result = _disable(stage)
        assert result.revoked_authorization_ids == []
        [dispatched] = result.already_dispatched
        assert dispatched.authorization_id == _authorization(stage, started).public_id
        assert dispatched.stage_run_id == started.stage_run.id and dispatched.provider_contact == "not_contacted"
        assert stage.adapter.calls == 0
        stage.gateway.release.set()
        wait_for(lambda: stage.job(started.job_id).status in ("succeeded", "failed"))
    finally:
        worker.stop()
    assert _authorization(stage, started).status == "dispatched"
    assert stage.adapter.calls == 1 and len(stage.ledger()) == 1
    view = stage.workflows().get_stage_run(started.stage_run.id)
    assert view.provider_contact == "contacted" and view.status == "succeeded"
    assert [item.kind for item in view.outputs] == ["research_package_version"]  # by the normal persist rules


def test_t_dsp_3_disable_and_boundary_race_50_times_with_exactly_one_outcome(stage):
    spec = default_registry().latest("research")
    cloud = CloudProcessingService(stage.world.database, clock=stage.world.clock)
    rng = random.Random(20261122)
    for iteration in range(50):
        stage.world.enable_cloud()
        public_id, job_id, stage_run_id = insert_stage_run(stage.world, stage.run_id, job_status="running",
                                                           authorization_status="consumed")
        with stage.world.database.read() as session:
            row = session.get(WorkflowStageRun, stage_run_id)
            run = session.get(WorkflowRun, row.run_id)
            project = session.get(Project, run.project_id)
            context = StageRunContext(
                job_id=job_id, stage="research", stage_run_id=row.id, stage_run_public_id=public_id, run_id=run.id,
                run_public_id=run.public_id, project_id=project.id, project_public_id=project.public_id,
                package_id=run.research_package_id, topic=run.topic, input_refs={}, authorization_id=row.authorization_id,
                spec=spec, model=ModelReference(provider_id="gemini", model_id=MODEL_ID))
        barrier = threading.Barrier(2)
        outcome: dict = {}

        def boundary():
            barrier.wait(10)
            try:
                dispatch_boundary(stage.world.database, context, enabled=True, now=stage.world.clock())
                outcome["calls"] = 1  # only after the boundary committed would the adapter be called
            except StageFailed as exc:
                outcome["boundary"] = exc.category

        def disable():
            barrier.wait(10)
            outcome["disable"] = cloud.disable(stage.world.project_id, expected_version=stage.world.project_version())

        threads = [threading.Thread(target=boundary), threading.Thread(target=disable)]
        rng.shuffle(threads)
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        with stage.world.database.read() as session:
            authorization = session.get(AIRunAuthorization, context.authorization_id)
        disabled = outcome["disable"]
        if authorization.status == "dispatched":  # boundary first
            assert outcome.get("calls") == 1 and "boundary" not in outcome
            # (earlier iterations' dispatched authorizations are listed too: they stay beyond recall)
            assert authorization.public_id in [item.authorization_id for item in disabled.already_dispatched]
            assert authorization.public_id not in disabled.revoked_authorization_ids
        else:  # disable first
            assert authorization.status == "revoked", iteration
            assert outcome.get("calls") is None and outcome["boundary"] == "project_confidential"
            assert authorization.public_id in disabled.revoked_authorization_ids
            assert all(item.authorization_id != authorization.public_id for item in disabled.already_dispatched)
        assert authorization.dispatched_at is None or authorization.revoked_at is None  # never both
        with stage.world.database.write() as session:
            session.execute(Job.__table__.update().where(Job.id == job_id)
                            .values(status="failed", lease_owner=None, lease_expires_at=None))
    assert stage.adapter.calls == 0  # the race test calls no adapter at all


def test_the_boundary_refuses_a_cancelled_job_and_a_disabled_flag(stage):
    public_id, job_id, stage_run_id = insert_stage_run(stage.world, stage.run_id, job_status="running",
                                                       authorization_status="consumed")
    with stage.world.database.read() as session:
        row = session.get(WorkflowStageRun, stage_run_id)
        run = session.get(WorkflowRun, row.run_id)
        project = session.get(Project, run.project_id)
    context = StageRunContext(
        job_id=job_id, stage="research", stage_run_id=row.id, stage_run_public_id=public_id, run_id=run.id,
        run_public_id=run.public_id, project_id=project.id, project_public_id=project.public_id,
        package_id=run.research_package_id, topic=run.topic, input_refs={}, authorization_id=row.authorization_id,
        spec=default_registry().latest("research"), model=ModelReference(provider_id="gemini", model_id=MODEL_ID))
    with pytest.raises(StageFailed) as disabled:
        dispatch_boundary(stage.world.database, context, enabled=False, now=stage.world.clock())
    assert disabled.value.category == "disabled"
    JobQueue(stage.world.database, clock=stage.world.clock).request_cancel(job_id)
    from app.jobs.runtime import JobCancelled

    with pytest.raises(JobCancelled):
        dispatch_boundary(stage.world.database, context, enabled=True, now=stage.world.clock())
    with stage.world.database.read() as session:
        assert session.get(AIRunAuthorization, context.authorization_id).status == "consumed"
