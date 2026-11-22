"""M3.1-C: the Research stage end to end on the real JobRunner, ModelGateway and ledger, with a mock adapter.

T-RUN-1, T-RUN-2 (research approval), T-LED-1/2, T-AUTH-1..3 (worker side), T-INJ-1/2, T-PRIV-1, T-ART-1, T-LIM-3..5
(stage-start dry render), T-DSP-6, and the failure categories of spec §11. Restart, cancellation and dispatch-race
tests are in ``test_research_recovery.py``. No test calls a real provider or uses a real credential.
"""

from __future__ import annotations

import json
import sqlite3

import pytest
from sqlalchemy import select

from app.db.models import (
    AIRunAuthorization, Approval, Claim, ClaimEvidence, Job, JobLog, ResearchPackageVersion, SnapshotExtraction,
    WorkflowStageOutput,
)
from app.research.packages import ClaimInput, EvidenceInput
from app.workflows.runs import WorkflowService
from tests.workflows.research_harness import claim, evidence, make_stage, no_write_transaction_open, output_json

HTML = "<html><head><script>steal()</script></head><body><p>Tom &amp; Jerry visit Leonida.</p></body></html>"
TEXT = "Rockstar confirmed alligators in Leonida.\nVice City returns in 2026."


@pytest.fixture
def stage(layout):
    value = make_stage(layout)
    yield value
    value.close()


def _version(stage, public_id: str) -> ResearchPackageVersion:
    with stage.world.database.read() as session:
        return session.scalars(select(ResearchPackageVersion).where(ResearchPackageVersion.public_id == public_id)).one()


def _artifact(stage, started, name: str) -> dict:
    path = stage.world.layout.resolve_inside(
        f"projects/{stage.world.project_id}/workflows/{stage.run_id}/stages/{started.stage_run.id}/{name}")
    return json.loads(path.read_text(encoding="utf-8"))


def test_t_run_1_research_creates_one_capped_agent_version_and_awaits_approval(stage):
    text_id = stage.add_source(TEXT, title="Newswire")
    html_id = stage.add_source(HTML, content_type="text/html", title="Fan page")
    stage.adapter.text = output_json(claims=[
        claim("Alligators appear in Leonida.", [evidence("S1", "alligators in Leonida"),
                                                evidence("S1", "Alligators in Leonida")]),  # near miss: dropped
        claim("Tom and Jerry visit.", [evidence("S2", "Tom & Jerry visit Leonida."),
                                       evidence("S2", "Tom &amp; Jerry")], criticality="critical"),  # raw HTML: dropped
        claim("It is the best game.", [], criticality="low", proposed="opinion"),
    ])
    started = stage.start([text_id, html_id])
    # Keep this probe free of unrelated SQLite writers: one worker slot means no follow-up claim, and a long
    # heartbeat interval means the keeper cannot write while the provider adapter checks the dispatch boundary.
    job = stage.run_to_end(started.job_id, heartbeat_seconds=3600, light_slots=1)
    assert job.status == "succeeded", job.error_redacted

    result = json.loads(job.result_json)
    assert len(result["outputs"]) == 1 and result["outputs"][0]["kind"] == "research_package_version"
    version = _version(stage, result["outputs"][0]["id"])
    assert version.origin == "agent" and version.content_sha256 == result["outputs"][0]["content_sha256"]
    assert version.created_by_stage_run_id == stage.stage_run_row(started.stage_run.id).id
    with stage.world.database.read() as session:
        claims = list(session.scalars(select(Claim).where(Claim.package_version_id == version.id)
                                      .order_by(Claim.ordinal)))
        assert [row.disposition for row in claims] == ["unresolved", "unresolved", "opinion"]
        rows = {row.id: list(session.scalars(select(ClaimEvidence).where(ClaimEvidence.claim_id == row.id)))
                for row in claims}
        outputs = list(session.scalars(select(WorkflowStageOutput)))
    first, second, third = (rows[row.id] for row in claims)
    assert [(item.locator_type, item.locator) for item in first] == [("text_quote", "alligators in Leonida")]
    assert [(item.locator_type, item.locator) for item in second] == [("extract_quote", "Tom & Jerry visit Leonida.")]
    assert second[0].extraction_id is not None and second[0].extraction_sha256 is not None and third == []
    assert len(outputs) == 1 and outputs[0].output_public_id == version.public_id

    # One ledger row: research_package, attributed to the job and the project; cost unknown (NULL), never zero.
    ledger = stage.ledger()
    assert len(ledger) == 1 and ledger[0].purpose == "research_package" and ledger[0].outcome == "succeeded"
    assert ledger[0].job_id == job.id and ledger[0].project_id == job.project_id
    assert ledger[0].cost_nano_units is None and result["ledger_attempt_ids"] == [ledger[0].id]
    # T-DSP-6: no application write transaction (dispatch boundary, ledger, queue, persist) is open when the
    # provider request starts.
    assert stage.adapter.calls == 1 and stage.adapter.open_writes_at_request == [0]

    service = stage.workflows()
    run = service.get_run(stage.run_id)
    assert run.state == "awaiting_research_approval" and run.ledger.attempts == 1
    assert run.ledger.unknown_cost_attempts == 1 and run.ledger.totals == []  # T-LED-2
    view = service.get_stage_run(started.stage_run.id)
    assert view.status == "succeeded" and view.provider_contact == "contacted" and view.error_category is None
    assert [(item.kind, item.id) for item in view.outputs] == [("research_package_version", version.public_id)]
    assert view.input_sha256 == result["input_sha256"] and view.validated_output_sha256 == \
        result["validated_output_sha256"]
    assert view.authorization.status == "dispatched" and view.authorization.dispatched_at is not None

    issues = _artifact(stage, started, "output.json")["issues"]
    assert {"code": "quote_not_verified", "claim": 1, "evidence": 2, "source_ref": "S1"} in issues
    assert {"code": "quote_missing", "claim": 2, "evidence": 2, "source_ref": "S2"} in issues
    assert sum(1 for issue in issues if issue["code"] == "disposition_capped") == 2


def test_t_dsp_6_write_lock_probe_detects_a_real_open_transaction(stage):
    connection = sqlite3.connect(stage.world.database.path, timeout=0)
    try:
        connection.execute("BEGIN IMMEDIATE")
        assert no_write_transaction_open(stage.world.database.path) is False
    finally:
        connection.rollback()
        connection.close()
    assert no_write_transaction_open(stage.world.database.path) is True


def test_t_dsp_6_the_tracker_detects_a_write_transaction_held_across_provider_io(stage, monkeypatch):
    """Negative control, end to end: a write transaction deliberately held open around the provider request (after
    the ledger insert, so nothing waits on it) is caught by the same T-DSP-6 assertion."""
    generate = stage.adapter.generate

    async def holds_a_transaction_across_io(*args, **kwargs):
        with stage.world.database.write():
            return await generate(*args, **kwargs)

    monkeypatch.setattr(stage.adapter, "generate", holds_a_transaction_across_io)
    stage.adapter.text = output_json()
    started = stage.start([stage.add_source(TEXT)])
    stage.run_to_end(started.job_id, heartbeat_seconds=3600, light_slots=1)
    assert stage.adapter.calls == 1 and stage.adapter.open_writes_at_request == [1]


def test_t_evidence_1_extraction_disappearing_after_provider_call_fails_as_integrity(stage, monkeypatch):
    snapshot_id = stage.add_source(HTML, content_type="text/html", title="Fan page")
    stage.adapter.text = output_json(claims=[claim(
        "Tom and Jerry visit.", [evidence("S1", "Tom & Jerry visit Leonida.")],
    )])
    generate = stage.adapter.generate

    async def remove_extraction_after_generation(*args, **kwargs):
        response = await generate(*args, **kwargs)
        with stage.world.database.read() as session:
            extraction = session.scalars(select(SnapshotExtraction)).one()
            artifact = stage.world.layout.resolve_inside(extraction.artifact_path)
        artifact.unlink()
        return response

    monkeypatch.setattr(stage.adapter, "generate", remove_extraction_after_generation)
    started = stage.start([snapshot_id])
    job = stage.run_to_end(started.job_id)

    assert job.status == "failed"
    assert stage.stage_run_row(started.stage_run.id).error_category == "evidence_integrity"
    with stage.world.database.read() as session:
        assert session.scalars(select(ResearchPackageVersion)).all() == []
        assert session.scalars(select(WorkflowStageOutput)).all() == []


@pytest.mark.parametrize("window", ["validate", "persist"])
def test_t_evidence_1_an_unreadable_extraction_artifact_fails_as_integrity(stage, monkeypatch, window):
    """A non-missing OSError (here PermissionError) reading the extraction artifact, in the window after the provider
    call (4-validate) or inside the persist transaction (5-persist), fails closed as ``evidence_integrity``."""
    import pathlib

    from app.workflows import stages

    snapshot_id = stage.add_source(HTML, content_type="text/html", title="Fan page")
    stage.adapter.text = output_json(claims=[claim("Tom and Jerry visit.",
                                                   [evidence("S1", "Tom & Jerry visit Leonida.")])])
    blocked: set[pathlib.Path] = set()
    original_read_bytes = pathlib.Path.read_bytes

    def read_bytes(self):
        if self.resolve() in blocked:
            raise PermissionError(13, "access denied (test)")
        return original_read_bytes(self)

    def block_the_extraction():
        with stage.world.database.read() as session:
            extraction = session.scalars(select(SnapshotExtraction)).one()
        blocked.add(stage.world.layout.resolve_inside(extraction.artifact_path).resolve())

    if window == "validate":
        generate = stage.adapter.generate

        async def block_after_generation(*args, **kwargs):
            response = await generate(*args, **kwargs)
            block_the_extraction()
            return response

        monkeypatch.setattr(stage.adapter, "generate", block_after_generation)
    else:
        persist = stages.persist

        def block_then_persist(*args, **kwargs):
            block_the_extraction()
            return persist(*args, **kwargs)

        monkeypatch.setattr(stages, "persist", block_then_persist)
    monkeypatch.setattr(pathlib.Path, "read_bytes", read_bytes)
    started = stage.start([snapshot_id])
    job = stage.run_to_end(started.job_id)

    assert job.status == "failed" and "evidence_integrity" in job.error_redacted
    assert stage.stage_run_row(started.stage_run.id).error_category == "evidence_integrity"
    assert stage.adapter.calls == 1
    steps = {step.name: step.status for step in stage.world.queue().steps(started.job_id)}
    assert steps["3-generate"] == "succeeded"
    assert steps.get("4-validate") == ("running" if window == "validate" else "succeeded")
    with stage.world.database.read() as session:
        assert session.scalars(select(ResearchPackageVersion)).all() == []
        assert session.scalars(select(WorkflowStageOutput)).all() == []


@pytest.mark.parametrize("window", ["existing_record", "after_extract"])
def test_t_evidence_1_an_unreadable_extraction_at_assembly_fails_as_integrity(stage, monkeypatch, window):
    """2-assemble: a PermissionError reading the extraction artifact fails closed as ``evidence_integrity`` before
    any provider call, both when a recorded extraction is re-verified by ``ExtractionService.extract`` and when the
    freshly recorded one is verified afterwards."""
    import pathlib

    from app.workflows.extractions import ExtractionService

    snapshot_id = stage.add_source(HTML, content_type="text/html", title="Fan page")
    blocked: set[pathlib.Path] = set()
    original_read_bytes = pathlib.Path.read_bytes

    def read_bytes(self):
        if self.resolve() in blocked:
            raise PermissionError(13, "access denied (test)")
        return original_read_bytes(self)

    def block_the_extraction():
        with stage.world.database.read() as session:
            extraction = session.scalars(select(SnapshotExtraction)).one()
        blocked.add(stage.world.layout.resolve_inside(extraction.artifact_path).resolve())

    if window == "existing_record":
        ExtractionService(stage.world.database, stage.world.layout).extract(snapshot_id)  # recorded by an earlier run
        block_the_extraction()
    else:
        extract = ExtractionService.extract

        def extract_then_block(self, *args, **kwargs):
            result = extract(self, *args, **kwargs)
            block_the_extraction()
            return result

        monkeypatch.setattr(ExtractionService, "extract", extract_then_block)
    monkeypatch.setattr(pathlib.Path, "read_bytes", read_bytes)
    started = stage.start([snapshot_id])
    job = stage.run_to_end(started.job_id)

    assert job.status == "failed" and "evidence_integrity" in job.error_redacted
    assert stage.stage_run_row(started.stage_run.id).error_category == "evidence_integrity"
    assert stage.adapter.calls == 0 and stage.ledger() == []
    with stage.world.database.read() as session:
        assert session.scalars(select(AIRunAuthorization.status)).all() == ["consumed"]  # never dispatched
        assert session.scalars(select(ResearchPackageVersion)).all() == []
        assert session.scalars(select(WorkflowStageOutput)).all() == []
