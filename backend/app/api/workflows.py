"""AI workflow endpoints (M3.1-A; spec ``docs/roadmap/M3_1_IMPLEMENTATION_SPEC.md`` §12.3).

Strict bodies, public UUIDs only: no internal key, job internals beyond the public job ID, filesystem path, prompt
or model output ever leaves these routes. Every ``GET`` is read-only. The authorization and stage-start routes return
``409`` while ``STUDIO_ENABLE_AI_WORKFLOWS`` is off. With it on, only the Research stage has a handler (M3.1-C); the
other stage starts return ``409 stage handler not available``. Nothing here calls an AI provider: a started stage runs
in the worker.

Not part of this batch: the script-version approve/reject routes (M3.1-D).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, FastAPI, HTTPException, Path, Query, Request, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.api.projects import ProjectOut
from app.api.projects import _out as _project_out  # selects public fields only (never internal_id)
from app.api.research import (
    Cursor, IdempotencyKey, Limit, Sha256, _decode_time_cursor, _encode_time_cursor,
)
from app.research.common import (
    ResearchConflictError, ResearchNotFoundError, ResearchValidationError, SnapshotIntegrityError,
)
from app.workflows.agentspec import default_registry as default_agent_specs
from app.workflows.authorizations import AuthorizationService
from app.workflows.cloud import ACKNOWLEDGEMENT_TEXT, ACKNOWLEDGEMENT_VERSION, CloudProcessingService
from app.workflows.extractions import ExtractionService
from app.workflows.runs import WorkflowService
from app.workflows.scripts import ScriptService

router = APIRouter(prefix="/api/v1", tags=["workflows"])

_Id = Annotated[uuid.UUID, Path(description="Public UUID")]
Stage = Literal["research", "strategy", "script", "factcheck"]
RunState = Literal["draft", "research_running", "awaiting_research_approval", "ready_for_strategy",
                   "strategy_running", "awaiting_plan_approval", "ready_for_script", "script_running",
                   "ready_for_factcheck", "factcheck_running", "awaiting_script_approval", "script_approved",
                   "stage_failed", "abandoned"]
StageStatus = Literal["running", "succeeded", "failed", "cancelled", "needs_verification"]
OutputKind = Literal["research_package_version", "content_plan_version", "script_version",
                     "fact_check_report.deterministic", "fact_check_report.agent"]
ProviderContact = Literal["not_contacted", "possibly_contacted", "contacted"]
_ProviderId = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9_-]*$")]
_ModelId = Annotated[str, Field(min_length=1, max_length=128)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


# --------------------------------------------------------------------------- schemas

class AcknowledgementOut(_Strict):
    version: str
    text: str


class EnableIn(_Strict):
    expected_version: int = Field(ge=1)
    acknowledgement_version: str = Field(min_length=1, max_length=64)


class DisableIn(_Strict):
    expected_version: int = Field(ge=1)


class AlreadyDispatchedOut(_Strict):
    authorization_id: str
    stage_run_id: str | None
    dispatched_at: datetime
    provider_contact: ProviderContact


class DisableOut(_Strict):
    project: ProjectOut
    #: Pending requests cancelled before anything was sent.
    revoked_authorization_ids: list[str]
    #: Already authorized for dispatch: cannot be recalled or revoked. ``provider_contact`` says whether the provider
    #: was contacted so far.
    already_dispatched: list[AlreadyDispatchedOut]


class RunCreateIn(_Strict):
    topic: str = Field(min_length=1, max_length=500)
    format: Literal["short", "long_form"]
    idempotency_key: IdempotencyKey | None = None


class RunOut(_Strict):
    id: str
    project_id: str
    topic: str
    format: Literal["short", "long_form"]
    research_package_id: str
    version: int
    created_at: datetime
    abandoned_at: datetime | None
    state: RunState
    failed_stage: Stage | None
    error_category: str | None
    stale_reasons: list[str]
    next_allowed_stage: Stage | None
    warnings: list[str]


class AgentSpecRefIn(_Strict):
    id: str = Field(min_length=1, max_length=32, pattern=r"^[a-z][a-z0-9_]*$")
    version: int = Field(ge=1)
    sha256: Sha256


class AgentSpecRefOut(_Strict):
    id: str
    version: int
    sha256: str


class AgentSpecOut(_Strict):
    id: str
    version: int
    sha256: str
    purpose: str
    output_schema: str


class AgentSpecListOut(_Strict):
    agent_specs: list[AgentSpecOut]


class WorkflowModelIn(_Strict):
    provider_id: _ProviderId
    model_id: _ModelId


class WorkflowModelOut(_Strict):
    provider_id: str
    model_id: str


class AuthorizationIn(_Strict):
    stage: Stage
    model: WorkflowModelIn
    privacy_class: Literal["cloud_acknowledged"]
    acknowledgement_version: str = Field(min_length=1, max_length=64)


class AuthorizationOut(_Strict):
    id: str
    workflow_run_id: str
    stage: Stage
    provider_id: str
    model_id: str
    purpose: Literal["research_package", "content_plan", "script_draft", "fact_check"]
    privacy_class: Literal["cloud_acknowledged"]
    acknowledgement_version: str
    max_attempts: int
    cost_status: Literal["unknown", "price_snapshot"]
    price_snapshot: dict | None
    status: Literal["granted", "consumed", "dispatched", "revoked"]
    created_at: datetime
    expires_at: datetime
    consumed_at: datetime | None
    dispatched_at: datetime | None
    revoked_at: datetime | None
    revoked_reason: str | None


class AuthorizationCreatedOut(_Strict):
    authorization: AuthorizationOut
    disclosure: str


class OutputOut(_Strict):
    kind: OutputKind
    id: str
    content_sha256: str


class StageRunOut(_Strict):
    id: str
    workflow_run_id: str
    stage: Stage
    attempt: int
    status: StageStatus
    job_id: str
    error_category: str | None
    agent_spec: AgentSpecRefOut
    model: WorkflowModelOut
    input_refs: dict
    generate_on_blocking: bool | None
    created_at: datetime
    authorization: AuthorizationOut
    provider_contact: ProviderContact
    ledger_attempt_ids: list[str]
    #: SHA-256 of the stage's input bundle and of its validated output (never the files, their paths or content).
    input_sha256: str | None
    validated_output_sha256: str | None
    #: ``workflow_stage_outputs`` in OUTPUT_KIND_RANK order (never alphabetical).
    outputs: list[OutputOut]
    deterministic_report: OutputOut | None
    agent_report: OutputOut | None


class LedgerTotalOut(_Strict):
    currency: str | None
    cost_nano_units: int | None


class LedgerOut(_Strict):
    attempts: int
    #: Attempts whose cost is unknown (NULL); unknown is never reported as zero.
    unknown_cost_attempts: int
    totals: list[LedgerTotalOut]


class RunDetailOut(RunOut):
    stage_runs: list[StageRunOut]
    ledger: LedgerOut


class RunListOut(_Strict):
    workflow_runs: list[RunOut]
    next_cursor: str | None


class StageStartOut(_Strict):
    stage_run: StageRunOut
    job_id: str
    status_url: str


class _StageIn(_Strict):
    authorization_id: uuid.UUID
    agent_spec: AgentSpecRefIn
    idempotency_key: IdempotencyKey | None = None


class ResearchStageIn(_StageIn):
    snapshot_ids: list[uuid.UUID] = Field(min_length=1, max_length=20)


class StrategyStageIn(_StageIn):
    package_version_id: uuid.UUID
    brief: str | None = Field(default=None, max_length=2000)


class ScriptStageIn(_StageIn):
    plan_version_id: uuid.UUID


class FactCheckStageIn(_StageIn):
    script_version_id: uuid.UUID
    generate_on_blocking: bool = False


class ExtractionIntegrityOut(_Strict):
    #: The extraction artifact against its recorded SHA-256 and size.
    status: Literal["verified", "mismatch", "missing"]
    #: The recorded raw snapshot hash against the snapshot's current hash.
    snapshot_binding: Literal["matches", "mismatch"]
    #: The raw snapshot file against its recorded SHA-256 and size.
    raw_snapshot: Literal["verified", "mismatch", "missing"]
    #: Re-running the recorded extractor on the verified raw bytes reproduces the recorded SHA-256 and size;
    #: ``not_checked`` only when the raw snapshot itself does not verify.
    derivation: Literal["verified", "mismatch", "not_checked"]
    computed_sha256: str | None
    computed_size_bytes: int | None


class ExtractionOut(_Strict):
    id: str
    snapshot_id: str
    source_id: str
    snapshot_sha256: str
    extractor: str
    sha256: str
    size_bytes: int
    truncated: bool
    created_at: datetime
    integrity: ExtractionIntegrityOut
    #: Untrusted extracted text (plain text, never HTML); null unless every integrity fact verifies.
    text: str | None


class SceneOut(_Strict):
    heading: str
    narration: str
    on_screen_text: str | None
    visual_intent: str
    claim_ids: list[str]


class ScriptVersionOut(_Strict):
    id: str
    script_id: str
    version: int
    content_plan_version_id: str
    format: Literal["short", "long_form"]
    content_sha256: str
    size_bytes: int
    word_count: int
    estimated_seconds: int
    origin: Literal["human", "agent"]
    created_by_stage_run_id: str | None
    created_at: datetime
    is_latest: bool
    stale_reasons: list[str]
    decision: Literal["approved", "rejected"] | None
    title_working: str | None
    scenes: list[SceneOut] | None
    integrity: Literal["verified", "mismatch", "missing"] | None


class ScriptOut(_Strict):
    id: str
    project_id: str
    content_plan_id: str
    created_at: datetime
    version_count: int
    latest_version: ScriptVersionOut | None


class FindingOut(_Strict):
    id: str
    ordinal: int
    origin: Literal["deterministic", "agent"]
    code: str | None
    scene: int | None
    sentence: str | None
    assessment: Literal["supported", "contradicted", "unsupported", "speculation"] | None
    claim_ids: list[str]
    quote: str | None
    snapshot_id: str | None
    extraction_id: str | None
    note: str | None
    blocking: bool


class ReportOut(_Strict):
    id: str
    script_version_id: str
    kind: Literal["deterministic", "agent"]
    script_sha256: str
    content_sha256: str
    stage_run_id: str
    blocking_count: int
    created_at: datetime
    valid: bool
    invalid_reasons: list[str]
    findings: list[FindingOut]


# --------------------------------------------------------------------------- helpers

def _settings(request: Request):
    return request.app.state.settings


def _workflows(request: Request) -> WorkflowService:
    state = request.app.state
    return WorkflowService(state.database, state.layout, enabled=_settings(request).enable_ai_workflows, queue=state.queue,
                           registry=state.registry)


def _authorizations(request: Request) -> AuthorizationService:
    return AuthorizationService(request.app.state.database, request.app.state.layout, enabled=_settings(request).enable_ai_workflows)


def _call(function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except ResearchNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from None
    except (ResearchConflictError, SnapshotIntegrityError) as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    except ResearchValidationError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None


def _out(model: type[BaseModel], view: object) -> BaseModel:
    return model.model_validate(jsonable_encoder(view))


def _start(request: Request, run_id: uuid.UUID, stage: str, body: _StageIn, inputs: dict,
           generate_on_blocking: bool | None = None) -> StageStartOut:
    result = _call(_workflows(request).start_stage, str(run_id), stage, authorization_id=str(body.authorization_id),
                   agent_spec=body.agent_spec.model_dump(), inputs=inputs,
                   generate_on_blocking=generate_on_blocking, idempotency_key=body.idempotency_key)
    return StageStartOut(stage_run=_out(StageRunOut, result.stage_run), job_id=result.job_id,
                         status_url=f"/api/v1/workflow-stage-runs/{result.stage_run.id}")


# --------------------------------------------------------------------------- cloud processing

@router.get("/ai/cloud-processing-acknowledgement", response_model=AcknowledgementOut)
def cloud_processing_acknowledgement() -> AcknowledgementOut:
    return AcknowledgementOut(version=ACKNOWLEDGEMENT_VERSION, text=ACKNOWLEDGEMENT_TEXT)


@router.post("/projects/{project_id}/cloud-processing/enable", response_model=ProjectOut)
def enable_cloud_processing(request: Request, project_id: _Id, body: EnableIn):
    """Explicit opt-in with the current acknowledgement version (409 on a stale version of either)."""
    view = _call(CloudProcessingService(request.app.state.database).enable, str(project_id),
                 expected_version=body.expected_version, acknowledgement_version=body.acknowledgement_version)
    return _project_out(view)


@router.post("/projects/{project_id}/cloud-processing/disable", response_model=DisableOut)
def disable_cloud_processing(request: Request, project_id: _Id, body: DisableIn):
    """Back to confidential, effective immediately; revokes granted and consumed authorizations in the same
    transaction. Dispatched requests are reported, never recalled."""
    result = _call(CloudProcessingService(request.app.state.database).disable, str(project_id),
                   expected_version=body.expected_version)
    return DisableOut(project=_project_out(result.project),
                      revoked_authorization_ids=result.revoked_authorization_ids,
                      already_dispatched=[_out(AlreadyDispatchedOut, item) for item in result.already_dispatched])


# --------------------------------------------------------------------------- runs

@router.post("/projects/{project_id}/workflow-runs", response_model=RunOut, status_code=status.HTTP_201_CREATED,
             responses={200: {"model": RunOut, "description": "Idempotent replay"}})
def create_run(request: Request, response: Response, project_id: _Id, body: RunCreateIn):
    view, created = _call(_workflows(request).create_run, str(project_id), topic=body.topic, format=body.format,
                          idempotency_key=body.idempotency_key)
    if not created:
        response.status_code = status.HTTP_200_OK
    return _out(RunOut, view)


@router.get("/projects/{project_id}/workflow-runs", response_model=RunListOut)
def list_runs(request: Request, project_id: _Id, limit: Limit = 50, cursor: Cursor = None):
    rows, after = _call(_workflows(request).list_runs, str(project_id), limit=limit,
                        after=_decode_time_cursor(cursor))
    return RunListOut(workflow_runs=[_out(RunOut, view) for view in rows], next_cursor=_encode_time_cursor(after))


@router.get("/workflow-runs/{run_id}", response_model=RunDetailOut)
def get_run(request: Request, run_id: _Id):
    return _out(RunDetailOut, _call(_workflows(request).get_run, str(run_id)))


@router.post("/workflow-runs/{run_id}/abandon", response_model=RunOut)
def abandon_run(request: Request, run_id: _Id, body: DisableIn):
    return _out(RunOut, _call(_workflows(request).abandon, str(run_id), expected_version=body.expected_version))


@router.post("/workflow-runs/{run_id}/authorizations", response_model=AuthorizationCreatedOut,
             status_code=status.HTTP_201_CREATED)
def create_authorization(request: Request, run_id: _Id, body: AuthorizationIn):
    """Fails closed (409) when workflows are disabled, the project is confidential, the acknowledgement is stale, the
    run is not at this stage, or the model is not enabled and available."""
    view, disclosure = _call(_authorizations(request).create, str(run_id), stage=body.stage,
                             provider_id=body.model.provider_id, model_id=body.model.model_id,
                             privacy_class=body.privacy_class, acknowledgement_version=body.acknowledgement_version)
    return AuthorizationCreatedOut(authorization=_out(AuthorizationOut, view), disclosure=disclosure)


@router.post("/workflow-runs/{run_id}/stages/research", response_model=StageStartOut,
             status_code=status.HTTP_202_ACCEPTED)
def start_research(request: Request, run_id: _Id, body: ResearchStageIn):
    return _start(request, run_id, "research", body, {"snapshot_ids": [str(item) for item in body.snapshot_ids]})


@router.post("/workflow-runs/{run_id}/stages/strategy", response_model=StageStartOut,
             status_code=status.HTTP_202_ACCEPTED)
def start_strategy(request: Request, run_id: _Id, body: StrategyStageIn):
    return _start(request, run_id, "strategy", body,
                  {"package_version_id": str(body.package_version_id), "brief": body.brief})


@router.post("/workflow-runs/{run_id}/stages/script", response_model=StageStartOut,
             status_code=status.HTTP_202_ACCEPTED)
def start_script(request: Request, run_id: _Id, body: ScriptStageIn):
    return _start(request, run_id, "script", body, {"plan_version_id": str(body.plan_version_id)})


@router.post("/workflow-runs/{run_id}/stages/factcheck", response_model=StageStartOut,
             status_code=status.HTTP_202_ACCEPTED)
def start_factcheck(request: Request, run_id: _Id, body: FactCheckStageIn):
    return _start(request, run_id, "factcheck", body, {"script_version_id": str(body.script_version_id)},
                  generate_on_blocking=body.generate_on_blocking)


@router.get("/workflow-stage-runs/{stage_run_id}", response_model=StageRunOut)
def get_stage_run(request: Request, stage_run_id: _Id):
    return _out(StageRunOut, _call(_workflows(request).get_stage_run, str(stage_run_id)))


@router.get("/agent-specs", response_model=AgentSpecListOut)
def list_agent_specs() -> AgentSpecListOut:
    """Read-only: the code-resident AgentSpecs a stage start must name (``{id, version, sha256}``). Never the prompt
    templates, the system prompts or any file path."""
    return AgentSpecListOut(agent_specs=[
        AgentSpecOut(id=spec.id, version=spec.version, sha256=spec.sha256, purpose=spec.purpose,
                     output_schema=spec.output_schema) for spec in default_agent_specs().all()])


# --------------------------------------------------------------------------- records

@router.get("/snapshot-extractions/{extraction_id}", response_model=ExtractionOut)
def get_extraction(request: Request, extraction_id: _Id):
    service = ExtractionService(request.app.state.database, request.app.state.layout)
    return _out(ExtractionOut, _call(service.get, str(extraction_id)))


def _scripts(request: Request) -> ScriptService:
    return ScriptService(request.app.state.database, request.app.state.layout)


@router.get("/scripts/{script_id}", response_model=ScriptOut)
def get_script(request: Request, script_id: _Id):
    return _out(ScriptOut, _call(_scripts(request).get_script, str(script_id)))


@router.get("/script-versions/{version_id}", response_model=ScriptVersionOut)
def get_script_version(request: Request, version_id: _Id):
    return _out(ScriptVersionOut, _call(_scripts(request).get_version, str(version_id)))


@router.get("/fact-check-reports/{report_id}", response_model=ReportOut)
def get_report(request: Request, report_id: _Id):
    return _out(ReportOut, _call(_scripts(request).get_report, str(report_id)))


# --------------------------------------------------------------------------- validation errors

_PREFIXES = ("/api/v1/ai/cloud-processing-acknowledgement", "/api/v1/agent-specs", "/api/v1/workflow-runs",
             "/api/v1/workflow-stage-runs",
             "/api/v1/snapshot-extractions", "/api/v1/scripts", "/api/v1/script-versions",
             "/api/v1/fact-check-reports")
_PROJECT_CHILDREN = ("/workflow-runs", "/cloud-processing/")


def is_workflow_path(path: str) -> bool:
    if path.startswith(_PREFIXES):
        return True
    return path.startswith("/api/v1/projects/") and any(child in path for child in _PROJECT_CHILDREN)


def install_validation_handler(app: FastAPI) -> None:
    """Validation errors on workflow routes omit submitted values; other paths keep the earlier handler."""
    previous = app.exception_handlers.get(RequestValidationError)

    async def handler(request: Request, exc: RequestValidationError):
        if is_workflow_path(request.url.path):
            errors = [{key: error[key] for key in ("type", "loc", "msg") if key in error} for error in exc.errors()]
            return JSONResponse(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                                content=jsonable_encoder({"detail": errors}))
        if previous is not None:
            return await previous(request, exc)
        from fastapi.exception_handlers import request_validation_exception_handler
        return await request_validation_exception_handler(request, exc)

    app.add_exception_handler(RequestValidationError, handler)


__all__ = ["install_validation_handler", "is_workflow_path", "router"]
