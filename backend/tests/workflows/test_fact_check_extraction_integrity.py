from __future__ import annotations

import sqlite3

import pytest
from sqlalchemy import select

from app.db.models import (
    FactCheckFinding, FactCheckReport, Script, ScriptVersion, SnapshotExtraction, SourceSnapshot,
    WorkflowStageOutput, WorkflowStageRun,
)
from app.research.common import ResearchConflictError, ResearchValidationError
from app.research.sources import SnapshotInput, SourceInput
from app.workflows.extractions import ExtractionService
from app.workflows.scripts import FindingInput, ScriptService, persist_fact_check_report
from tests.workflows.helpers import db_file_digest, insert_stage_run, make_world
from tests.workflows.test_workflow_services import _approved_plan, _run


@pytest.fixture
def world(layout):
    value = make_world(layout)
    yield value
    value.database.dispose()


def _html_extraction(world, project_id: str | None = None, text: str = "<p>Verified words.</p>"):
    admitted = world.sources().admit(project_id or world.project_id, SourceInput(
        kind="text", title="HTML source", source_category="official", rights_status="public_reference"),
        SnapshotInput(content_type="text/html", text=text))
    extraction = ExtractionService(world.database, world.layout, clock=world.clock).extract(admitted.snapshot.id)
    return admitted.snapshot.id, extraction.extraction.id


def _report_context(world, finding: FindingInput):
    run = _run(world)
    package, plan = _approved_plan(world, run)
    script = ScriptService(world.database, world.layout, clock=world.clock).create_version(
        plan["id"], {"scenes": [{"heading": "H", "narration": "A line.", "visual_intent": "V",
                                  "claim_refs": package["claims"]}]})
    stage_public_id, _job, stage_id = insert_stage_run(world, run.id, stage="factcheck", job_status="succeeded")
    with world.database.write() as session:
        version = session.scalars(select(ScriptVersion).where(ScriptVersion.public_id == script.id)).one()
        stage = session.get(WorkflowStageRun, stage_id)
        report = persist_fact_check_report(session, world.layout, script_version=version, kind="deterministic",
                                           stage_run=stage, findings=[finding], now=world.clock())
        report_id = report.public_id
    return report_id, stage_public_id


def _counts(world):
    with world.database.read() as session:
        return tuple(session.query(model).count() for model in (FactCheckReport, FactCheckFinding,
                                                                WorkflowStageOutput))


@pytest.mark.parametrize("case", ["different_snapshot", "different_project"])
def test_persist_rejects_extraction_without_exact_snapshot_or_project(world, case):
    snapshot_a, extraction_a = _html_extraction(world)
    if case == "different_snapshot":
        _snapshot_b, extraction_b = _html_extraction(world, text="<p>Different bytes.</p>")
        finding = FindingInput(code="evidence", snapshot_id=snapshot_a, extraction_id=extraction_b)
    else:
        other_project = world.projects().create(name="Other project").id
        snapshot_b, extraction_b = _html_extraction(world, project_id=other_project)
        finding = FindingInput(code="evidence", snapshot_id=snapshot_b, extraction_id=extraction_b)
    before = _counts(world)
    with pytest.raises(ResearchValidationError):
        _report_context(world, finding)
    assert _counts(world) == before


def test_persist_accepts_correct_extraction_and_exact_quote(world):
    snapshot_id, extraction_id = _html_extraction(world)
    report_id, _ = _report_context(world, FindingInput(code="evidence", snapshot_id=snapshot_id,
                                                       extraction_id=extraction_id, quote="Verified words."))
    view = ScriptService(world.database, world.layout).get_report(report_id)
    assert view.valid and view.findings[0].quote == "Verified words."


@pytest.mark.parametrize("quote", ["not in extraction", "password=hunter2hunter2"])
def test_persist_rejects_nonmatching_or_credential_like_extraction_quote(world, quote):
    snapshot_id, extraction_id = _html_extraction(world)
    before = _counts(world)
    with pytest.raises(ResearchValidationError):
        _report_context(world, FindingInput(code="evidence", snapshot_id=snapshot_id,
                                            extraction_id=extraction_id, quote=quote))
    assert _counts(world) == before


def test_raw_snapshot_only_fact_check_finding_remains_compatible(world):
    report_id, _ = _report_context(world, FindingInput(code="snapshot", snapshot_id=world.snapshot_id))
    assert ScriptService(world.database, world.layout).get_report(report_id).valid


@pytest.mark.parametrize("damage", ["artifact", "missing", "raw", "derivation"])
def test_report_view_marks_unverifiable_extraction_invalid_and_get_is_read_only(world, damage):
    snapshot_id, extraction_id = _html_extraction(world)
    report_id, _ = _report_context(world, FindingInput(code="evidence", snapshot_id=snapshot_id,
                                                        extraction_id=extraction_id, quote="Verified words."))
    with world.database.read() as session:
        extraction = session.scalars(select(SnapshotExtraction).where(
            SnapshotExtraction.public_id == extraction_id)).one()
        snapshot = session.scalars(select(SourceSnapshot).where(SourceSnapshot.public_id == snapshot_id)).one()
        extraction_path = world.layout.resolve_inside(extraction.artifact_path)
        raw_path = world.layout.resolve_inside(snapshot.artifact_path)
        extraction_row_id = extraction.id
    if damage == "artifact":
        extraction_path.write_bytes(b"tampered")
    elif damage == "missing":
        extraction_path.unlink()
    elif damage == "raw":
        raw_path.write_bytes(b"<p>changed raw bytes</p>")
    else:
        # Simulate an invalid persisted extractor identifier despite the normal immutability trigger.
        with sqlite3.connect(world.database.path) as connection:
            connection.execute("DROP TRIGGER trg_snapshot_extractions_no_update")
            connection.execute("UPDATE snapshot_extractions SET extractor='unknown/9' WHERE id=?",
                               (extraction_row_id,))
    before = db_file_digest(world.database.path)
    service = ScriptService(world.database, world.layout)
    first = service.get_report(report_id)
    second = service.get_report(report_id)
    after = db_file_digest(world.database.path)
    assert not first.valid and not second.valid
    assert first.invalid_reasons and before == after


def test_corrupted_raw_snapshot_only_finding_makes_report_invalid(world):
    report_id, _ = _report_context(world, FindingInput(code="snapshot", snapshot_id=world.snapshot_id))
    with world.database.read() as session:
        snapshot = session.scalars(select(SourceSnapshot).where(SourceSnapshot.public_id == world.snapshot_id)).one()
        path = world.layout.resolve_inside(snapshot.artifact_path)
    path.write_bytes(b"corrupted raw-only evidence")
    view = ScriptService(world.database, world.layout).get_report(report_id)
    assert not view.valid and any("snapshot failed integrity" in reason for reason in view.invalid_reasons)


def test_extraction_requires_snapshot_and_failed_persistence_leaves_no_report_or_output(world):
    _snapshot_id, extraction_id = _html_extraction(world)
    before = _counts(world)
    with pytest.raises(ResearchValidationError, match="requires snapshot_id"):
        _report_context(world, FindingInput(code="evidence", extraction_id=extraction_id))
    assert _counts(world) == before
