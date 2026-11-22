"""M3.1-C: the Research stage end to end on the real JobRunner, ModelGateway and ledger, with a mock adapter.

T-RUN-1, T-RUN-2 (research approval), T-LED-1/2, T-AUTH-1..3 (worker side), T-INJ-1/2, T-PRIV-1, T-ART-1, T-LIM-3..5
(stage-start dry render), T-DSP-6, and the failure categories of spec §11. Restart, cancellation and dispatch-race
tests are in ``test_research_recovery.py``. No test calls a real provider or uses a real credential.
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from app.db.models import (
    AIRunAuthorization, Approval, Claim, ClaimEvidence, Job, JobLog, ResearchPackageVersion, WorkflowStageOutput,
)
from app.research.packages import ClaimInput, EvidenceInput
from app.workflows.runs import WorkflowService
from tests.workflows.research_harness import claim, evidence, make_stage, output_json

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
    job = stage.run_to_end(started.job_id)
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
    assert stage.adapter.calls == 1 and stage.adapter.write_lock_free == [True]  # T-DSP-6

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
