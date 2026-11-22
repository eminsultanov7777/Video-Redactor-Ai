"""Stage execution on the M1 ``JobRunner`` (M3.1 spec §3.1, §4, §5.1, §5.4, §8, §11).

A stage is a light job type with ``RetryPolicy.VERIFY`` and ``max_attempts = 1``, registered only while
``STUDIO_ENABLE_AI_WORKFLOWS`` is on and enqueued only by the stage-start route. :func:`run_stage` runs one stage
definition through fixed, named steps:

==============  ======================================================================================================
``1-authorize``  One ``BEGIN IMMEDIATE`` transaction: the payload matches the stage run, the flag is on, the
                 AgentSpec is the current one, the model is enabled and ``available``, the stage's inputs are still
                 fresh, then the authorization is consumed by compare-and-set (a confidential project revokes it).
``2-assemble``   Inputs verified and rendered deterministically; ``input.json`` (artifact step).
``3-generate``   Phase A, the dispatch boundary: one short ``BEGIN IMMEDIATE`` transaction re-checks the cancel
                 request, the flag and the project's opt-in and moves the authorization ``consumed → dispatched``.
                 Phase B, after that commit and outside any transaction: exactly one ``ModelGateway.generate`` call;
                 ``response.json`` (artifact step). Never re-run: phase A refuses an authorization that is not
                 ``consumed`` by this job, and the ledger refuses a second use of ``wf:<stage run>:generate``.
``4-validate``   Strict schema parse and the stage's deterministic checks; ``output.json`` (artifact step), written
                 even when the output is invalid so its issues are kept.
``5-persist``    The domain record **and** its ``workflow_stage_outputs`` row in one transaction, through
                 ``ctx.run_blocking`` (cancellation is deferred until it has committed). Idempotent on the stage run.
==============  ======================================================================================================

A definition with a ``precheck`` uses the six-step layout of the Fact Checker (``3-precheck`` persisted before
``4-generate``); the hook exists here, the Fact Checker itself does not (M3.1-D).

Artifacts are written create-only under ``projects/<project>/workflows/<run>/stages/<stage run>/``, from public IDs
only; their paths never leave the server. Failures raise :class:`StageFailed` with a category from spec §11, which is
recorded on the stage run (``error_category``) before the job fails. Job errors and logs carry stage names, hashes and
categories only, never prompts, source text, model output or secrets.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Protocol
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update

from app.ai.contracts import GenerationRequest, MessageRole, ModelReference, PromptMessage, UsageAttribution
from app.ai.errors import ProviderError
from app.ai.gateway import GatewayAccountingError
from app.db.engine import Database
from app.db.models import (
    AIModel, AIProvider, AIRunAuthorization, AIUsage, Job, JobStep, Project, WorkflowRun, WorkflowStageOutput,
    WorkflowStageRun,
)
from app.jobs.runtime import JobCancelled, JobContext, sha256_file
from app.jobs.states import LogLevel
from app.runtime.atomic import atomic_create_bytes
from app.storage.paths import DataLayout
from app.workflows.agentspec import AgentSpec, AgentSpecError, AgentSpecRegistry
from app.workflows.authorizations import AuthorizationStateError, consume, dispatch
from app.workflows.cloud import cloud_allowed
from app.workflows.state import OUTPUT_KIND_RANK, sort_outputs

log = logging.getLogger("studio.workflows")

STAGE_STEPS = ("1-authorize", "2-assemble", "3-generate", "4-validate", "5-persist")
PRECHECK_STAGE_STEPS = ("1-authorize", "2-assemble", "3-precheck", "4-generate", "5-validate", "6-persist")
INPUT_ARTIFACT = "input.json"
RESPONSE_ARTIFACT = "response.json"
OUTPUT_ARTIFACT = "output.json"
PRECHECK_ARTIFACT = "precheck.json"
_SHA256 = r"^[0-9a-f]{64}$"

OutputKind = Literal["research_package_version", "content_plan_version", "script_version",
                     "fact_check_report.deterministic", "fact_check_report.agent"]


# --------------------------------------------------------------------------- payload and result (spec §3.1)

class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class AgentSpecRef(_Strict):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")
    version: int = Field(ge=1, le=999_999)
    sha256: str = Field(pattern=_SHA256)


class StageModelRef(_Strict):
    provider_id: str = Field(min_length=1, max_length=64)
    model_id: str = Field(min_length=1, max_length=128)


class StagePayload(_Strict):
    """IDs and options only. The authorization travels as ``paid_use_grant_id`` because the M1 payload filter refuses
    every key containing "authorization" (M3.1-A deviation 3); it is not weakened for this."""

    workflow_run_id: UUID
    stage_run_id: UUID
    paid_use_grant_id: UUID
    agent_spec: AgentSpecRef
    model: StageModelRef


class StageOutputRef(_Strict):
    kind: OutputKind
    id: UUID
    content_sha256: str = Field(pattern=_SHA256)


class StageResult(_Strict):
    stage_run_id: UUID
    outputs: list[StageOutputRef] = Field(min_length=1, max_length=2)
    input_sha256: str = Field(pattern=_SHA256)
    validated_output_sha256: str = Field(pattern=_SHA256)
    ledger_attempt_ids: list[UUID] = Field(min_length=1, max_length=1)


class StageFailed(Exception):
    """A stage failure with its spec §11 category. The message is the category only: it reaches the job's error."""

    def __init__(self, category: str) -> None:
        super().__init__(f"stage failed: {category}")
        self.category = category


# --------------------------------------------------------------------------- the stage seen by a definition

@dataclass(frozen=True)
class StageRunContext:
    """Facts loaded for the stage run, from public IDs in the payload (internal keys stay server-side)."""

    job_id: str
    stage: str
    stage_run_id: int
    stage_run_public_id: str
    run_id: int
    run_public_id: str
    project_id: str
    project_public_id: str
    package_id: int
    topic: str
    input_refs: dict
    authorization_id: int
    spec: AgentSpec
    model: ModelReference

    @property
    def artifact_directory(self) -> str:
        """Relative to the data root, built from public UUIDs only (spec §7)."""
        return (f"projects/{self.project_public_id}/workflows/{self.run_public_id}/stages/"
                f"{self.stage_run_public_id}")


@dataclass(frozen=True)
class Persisted:
    kind: str
    public_id: str
    content_sha256: str


class StageDefinition(Protocol):
    stage: str
    #: The ``workflow_stage_outputs`` kinds a successful run registers (research/strategy/script: one).
    output_kinds: tuple[str, ...]
    #: Fact Checker hook (six steps); ``None`` for the five-step stages.
    precheck: Callable[..., Any] | None

    def check_inputs(self, session, layout: DataLayout, stage_run: StageRunContext) -> None:
        """Step 1 freshness and support checks, inside the authorize transaction; raises :class:`StageFailed`."""

    def assemble(self, database: Database, layout: DataLayout, stage_run: StageRunContext, nonce: str) -> dict:
        """Step 2: verify and render; return the ``input.json`` document (with ``messages``)."""

    def validate(self, database: Database, layout: DataLayout, stage_run: StageRunContext, input_document: dict,
                 text: str) -> dict:
        """Step 4: return the ``output.json`` document; ``valid`` is False when the output must not be persisted."""

    def persist(self, session, layout: DataLayout, stage_run: StageRunContext, output_document: dict,
                now: datetime) -> list[Persisted]:
        """Step 5, inside the persist transaction: re-check the gate, insert the record(s), return what was made."""


@dataclass(frozen=True)
class StageServices:
    enabled: bool
    agent_specs: Callable[[], AgentSpecRegistry]
    clock: Callable[[], datetime]
    new_nonce: Callable[[], str]


def step_names(definition: StageDefinition) -> tuple[str, ...]:
    return PRECHECK_STAGE_STEPS if definition.precheck is not None else STAGE_STEPS


# --------------------------------------------------------------------------- database operations (threads)

def load_stage_run(database: Database, job_id: str, payload: StagePayload, stage: str,
                   agent_specs: AgentSpecRegistry) -> StageRunContext:
    """Read the stage run named by the payload and check that payload, job and stage run agree."""
    with database.read() as session:
        found = session.execute(select(WorkflowStageRun, WorkflowRun, Project)
                                .join(WorkflowRun, WorkflowRun.id == WorkflowStageRun.run_id)
                                .join(Project, Project.id == WorkflowRun.project_id)
                                .where(WorkflowStageRun.public_id == str(payload.stage_run_id))).first()
        if found is None:
            raise StageFailed("input_invalid")
        stage_run, run, project = found
        authorization = session.get(AIRunAuthorization, stage_run.authorization_id)
        spec_ref = (stage_run.agent_spec_id, stage_run.agent_spec_version, stage_run.agent_spec_sha256)
        if stage_run.job_id != job_id or stage_run.stage != stage or run.public_id != str(payload.workflow_run_id) \
                or spec_ref != (payload.agent_spec.id, payload.agent_spec.version, payload.agent_spec.sha256) \
                or (stage_run.model_provider_id, stage_run.model_id) != (payload.model.provider_id,
                                                                         payload.model.model_id):
            raise StageFailed("input_invalid")
        if authorization is None or authorization.public_id != str(payload.paid_use_grant_id) \
                or authorization.run_id != run.id or authorization.stage != stage \
                or (authorization.model_provider_id, authorization.model_id) != (payload.model.provider_id,
                                                                                 payload.model.model_id):
            raise StageFailed("authorization_invalid")
        try:
            spec = agent_specs.resolve(*spec_ref)
            current = agent_specs.latest(stage_run.agent_spec_id)
        except AgentSpecError:
            raise StageFailed("input_invalid") from None
        if spec.id != stage or current.version != spec.version or spec.purpose != authorization.purpose:
            raise StageFailed("input_invalid")
        return StageRunContext(
            job_id=job_id, stage=stage, stage_run_id=stage_run.id, stage_run_public_id=stage_run.public_id,
            run_id=run.id, run_public_id=run.public_id, project_id=project.id, project_public_id=project.public_id,
            package_id=run.research_package_id, topic=run.topic, input_refs=json.loads(stage_run.input_refs_json),
            authorization_id=authorization.id, spec=spec,
            model=ModelReference(provider_id=stage_run.model_provider_id, model_id=stage_run.model_id))


def _model_usable(session, model: ModelReference) -> bool:
    found = session.execute(select(AIModel, AIProvider).join(AIProvider, AIProvider.id == AIModel.provider_id)
                            .where(AIModel.id == model.model_id, AIProvider.id == model.provider_id)).first()
    return found is not None and bool(found[0].enabled) and bool(found[1].enabled) \
        and found[0].availability == "available"


def authorize(database: Database, layout: DataLayout, stage_run: StageRunContext, definition: StageDefinition, *,
              enabled: bool, now: datetime) -> None:
    """Step ``1-authorize`` in one ``BEGIN IMMEDIATE`` transaction (spec §4, §5.3.1 rule 2).

    A revocation made by the confidentiality re-check is committed before the stage fails, so the authorization can
    never be consumed later."""
    failure: str | None = None
    with database.write() as session:
        if not enabled:
            raise StageFailed("disabled")
        run = session.get(WorkflowRun, stage_run.run_id)
        project = session.get(Project, stage_run.project_id)
        if run.abandoned_at is not None or project.status != "active":
            raise StageFailed("gate_no_longer_met")
        authorization = session.get(AIRunAuthorization, stage_run.authorization_id)
        if cloud_allowed(project):
            resumed = authorization.status == "consumed" and authorization.consumed_by_job_id == stage_run.job_id
            if not resumed:
                if authorization.status in ("consumed", "dispatched"):
                    raise StageFailed("authorization_consumed")
                if authorization.status == "revoked":
                    raise StageFailed("authorization_revoked")
            if not _model_usable(session, stage_run.model):
                raise StageFailed("model_unavailable")
            definition.check_inputs(session, layout, stage_run)
        # A confidential project reaches ``consume`` directly: it revokes a still-granted authorization and fails
        # with ``project_confidential`` (spec §5.3.1 rule 2), whatever else is wrong.
        try:
            consume(session, authorization, job_id=stage_run.job_id, now=now)
        except AuthorizationStateError as exc:
            failure = exc.category  # commit any revocation, then fail
    if failure is not None:
        raise StageFailed(failure)


def dispatch_boundary(database: Database, stage_run: StageRunContext, *, enabled: bool, now: datetime) -> None:
    """Phase A of the generate step (spec §5.4): the single, serialised ``consumed → dispatched`` point.

    The cancel request, the flag and the project's opt-in are read inside this ``BEGIN IMMEDIATE`` transaction, so a
    cancel or a cloud-processing disable that commits first always prevents the dispatch, and one that commits after
    it can no longer recall it. Nothing but SQLite runs here; the caller calls the gateway only after it returns."""
    failure: str | None = None
    cancelled = False
    with database.write() as session:
        job = session.get(Job, stage_run.job_id)
        if job.cancel_requested:
            cancelled = True
        elif not enabled:
            failure = "disabled"
        else:
            authorization = session.get(AIRunAuthorization, stage_run.authorization_id)
            try:
                dispatch(session, authorization, job_id=stage_run.job_id, now=now)
            except AuthorizationStateError as exc:
                failure = exc.category
    if cancelled:
        raise JobCancelled
    if failure is not None:
        raise StageFailed(failure)


def owned_stage_run_id(database: Database, job_id: str) -> int | None:
    """The stage run linked to this job (UNIQUE ``job_id``), whatever the payload says: a failure category is only
    ever recorded on the job's own stage run."""
    with database.read() as session:
        return session.scalar(select(WorkflowStageRun.id).where(WorkflowStageRun.job_id == job_id))


def record_failure(database: Database, stage_run_id: int, category: str) -> None:
    """Store the outcome fact once (the trigger allows NULL → non-NULL only)."""
    with database.write() as session:
        session.execute(update(WorkflowStageRun)
                        .where(WorkflowStageRun.id == stage_run_id, WorkflowStageRun.error_category.is_(None))
                        .values(error_category=category).execution_options(synchronize_session=False))


def register_outputs(session, stage_run_id: int, produced: list[Persisted], now: datetime,
                     id_factory: Callable[[], str]) -> None:
    for item in produced:
        if item.kind not in OUTPUT_KIND_RANK:
            raise ValueError(f"unknown output kind {item.kind!r}")  # a programming error
        session.add(WorkflowStageOutput(public_id=id_factory(), stage_run_id=stage_run_id, kind=item.kind,
                                        output_public_id=item.public_id, content_sha256=item.content_sha256,
                                        created_at=now))
    session.flush()


def persist(database: Database, layout: DataLayout, stage_run: StageRunContext, definition: StageDefinition,
            output_document: dict, *, now: datetime, id_factory: Callable[[], str]) -> None:
    """Step ``5-persist``: idempotent on the stage run. Existing output rows mean a crash after an earlier commit: the
    records are kept and returned, never duplicated (UNIQUE ``created_by_stage_run_id`` and ``(stage run, kind)``)."""
    with database.write() as session:
        existing = set(session.scalars(select(WorkflowStageOutput.kind)
                                       .where(WorkflowStageOutput.stage_run_id == stage_run.stage_run_id)))
        if set(definition.output_kinds) <= existing:
            return
        produced = definition.persist(session, layout, stage_run, output_document, now)
        if sorted(item.kind for item in produced) != sorted(definition.output_kinds):
            raise ValueError("the stage produced unexpected output kinds")  # a programming error
        register_outputs(session, stage_run.stage_run_id, produced, now, id_factory)


def stage_outputs(database: Database, stage_run_id: int, job_id: str) -> tuple[list[StageOutputRef], list[str]]:
    with database.read() as session:
        rows = sort_outputs(list(session.scalars(select(WorkflowStageOutput)
                                                 .where(WorkflowStageOutput.stage_run_id == stage_run_id))))
        attempts = list(session.scalars(select(AIUsage.id).where(AIUsage.job_id == job_id)
                                        .order_by(AIUsage.requested_at)))
    return ([StageOutputRef(kind=row.kind, id=UUID(row.output_public_id), content_sha256=row.content_sha256)
             for row in rows], attempts)


def step_hashes(session, job_id: str, definition_steps: tuple[str, ...]) -> tuple[str | None, str | None]:
    """The recorded ``input.json`` and ``output.json`` hashes of a stage run's job (read-only)."""
    names = {"input": definition_steps[1], "output": definition_steps[-2]}
    rows = {row.name: row for row in session.scalars(select(JobStep).where(
        JobStep.job_id == job_id, JobStep.name.in_(names.values()), JobStep.status == "succeeded"))}
    found = [rows.get(name) for name in (names["input"], names["output"])]
    return tuple(row.sha256 if row is not None else None for row in found)  # type: ignore[return-value]


# --------------------------------------------------------------------------- artifacts

def write_artifact(layout: DataLayout, stage_run: StageRunContext, name: str, document: dict) -> Path:
    """Create-only: an existing artifact is never replaced (``FileExistsError``)."""
    target = layout.resolve_inside(f"{stage_run.artifact_directory}/{name}")
    data = (json.dumps(document, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    atomic_create_bytes(target, data)
    if sha256_file(target) != _sha256(data):
        raise RuntimeError("an artifact did not verify after writing")
    return target


def read_artifact_document(path: Path) -> dict:
    value = json.loads(path.read_bytes().decode("utf-8"))
    if not isinstance(value, dict):
        raise ValueError("artifact is not a JSON object")
    return value


def _sha256(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


# --------------------------------------------------------------------------- the handler

def _generation_request(stage_run: StageRunContext, input_document: dict) -> GenerationRequest:
    messages = tuple(PromptMessage(role=MessageRole(item["role"]), content=item["content"])
                     for item in input_document["messages"])
    return GenerationRequest(model=stage_run.model, messages=messages,
                             max_output_tokens=stage_run.spec.max_output_tokens,
                             temperature=stage_run.spec.temperature)


async def run_stage(ctx: JobContext, definition: StageDefinition, services: StageServices,
                    id_factory: Callable[[], str]) -> StageResult:
    payload = StagePayload.model_validate(ctx.payload)
    database: Database = ctx.queue.database
    layout = ctx.layout
    steps = step_names(definition)
    stage_run_id: int | None = None
    try:
        stage_run = await ctx.run_blocking(load_stage_run, database, ctx.job.id, payload, definition.stage,
                                           services.agent_specs())
        stage_run_id = stage_run.stage_run_id

        async def authorize_step(_path: Path | None) -> None:
            await ctx.run_blocking(authorize, database, layout, stage_run, definition, enabled=services.enabled,
                                   now=services.clock())

        await ctx.step(steps[0], authorize_step)
        await ctx.log(f"{definition.stage}: authorization consumed")

        async def assemble() -> Path:
            document = await ctx.run_blocking(definition.assemble, database, layout, stage_run, services.new_nonce())
            return await ctx.run_blocking(write_artifact, layout, stage_run, INPUT_ARTIFACT, document)

        input_path, input_sha256, _size, _reused = await ctx.artifact_step(steps[1], assemble,
                                                                           verify=read_artifact_document)
        await ctx.log(f"{definition.stage}: input assembled ({input_sha256})")
        input_document = await ctx.run_blocking(read_artifact_document, input_path)

        if definition.precheck is not None:  # pragma: no cover - the Fact Checker arrives in M3.1-D
            raise NotImplementedError("the six-step precheck variant has no stage in M3.1-C")

        gateway = ctx.ai_gateway

        async def generate() -> Path:
            if gateway is None:
                raise StageFailed("model_unavailable")
            request = _generation_request(stage_run, input_document)
            # Phase A: the dispatch boundary. Phase B only after it committed, with no transaction open.
            await ctx.run_blocking(dispatch_boundary, database, stage_run, enabled=services.enabled,
                                   now=services.clock())
            attribution = UsageAttribution(
                purpose=stage_run.spec.purpose, gateway_request_id=uuid4(),
                idempotency_key=f"wf:{stage_run.stage_run_public_id}:generate", job_id=ctx.job.id,
                project_id=stage_run.project_id)
            try:
                response = await gateway.generate(request, attribution=attribution,
                                                  timeout_seconds=stage_run.spec.timeout_seconds)
            except ProviderError as exc:
                raise StageFailed(f"provider_error:{exc.category.value}") from None
            except GatewayAccountingError:
                raise StageFailed("accounting_error") from None
            document = {"text": response.text, "finish_reason": response.finish_reason.value,
                        "provider_request_id": response.provider_request_id,
                        "usage_source": response.usage_source.value, "input_tokens": response.input_tokens,
                        "output_tokens": response.output_tokens,
                        "cached_input_tokens": response.cached_input_tokens}
            return await ctx.run_blocking(write_artifact, layout, stage_run, RESPONSE_ARTIFACT, document)

        response_path, response_sha256, _size, _reused = await ctx.artifact_step(steps[2], generate,
                                                                                 verify=read_artifact_document)
        await ctx.log(f"{definition.stage}: response received ({response_sha256})")
        response_document = await ctx.run_blocking(read_artifact_document, response_path)

        async def validate() -> Path:
            document = await ctx.run_blocking(definition.validate, database, layout, stage_run, input_document,
                                              response_document["text"])
            path = await ctx.run_blocking(write_artifact, layout, stage_run, OUTPUT_ARTIFACT, document)
            if not document.get("valid"):
                raise StageFailed("invalid_output")  # the issues stay in output.json
            return path

        output_path, output_sha256, _size, _reused = await ctx.artifact_step(steps[3], validate,
                                                                             verify=read_artifact_document)
        output_document = await ctx.run_blocking(read_artifact_document, output_path)
        if not output_document.get("valid"):
            raise StageFailed("invalid_output")
        await ctx.log(f"{definition.stage}: output validated ({output_sha256})")

        async def persist_step(_path: Path | None) -> None:
            await ctx.run_blocking(persist, database, layout, stage_run, definition, output_document,
                                   now=services.clock(), id_factory=id_factory)

        await ctx.step(steps[4], persist_step)
        outputs, attempts = await ctx.run_blocking(stage_outputs, database, stage_run.stage_run_id, ctx.job.id)
        await ctx.log(f"{definition.stage}: {len(outputs)} output(s) persisted")
        return StageResult(stage_run_id=UUID(stage_run.stage_run_public_id), outputs=outputs,
                           input_sha256=input_sha256, validated_output_sha256=output_sha256,
                           ledger_attempt_ids=[UUID(value) for value in attempts])
    except StageFailed as exc:
        if stage_run_id is None:  # the payload did not match: record on the job's own stage run only
            stage_run_id = await ctx.run_blocking(owned_stage_run_id, database, ctx.job.id)
        if stage_run_id is not None:
            await ctx.run_blocking(record_failure, database, stage_run_id, exc.category)
        await ctx.log(f"{definition.stage} stage failed: {exc.category}", LogLevel.ERROR)
        raise
    except JobCancelled:
        raise
    except Exception as exc:  # never let an unexpected message (which could quote data) reach the job error
        log.error("%s stage failed unexpectedly (%s)", definition.stage, type(exc).__name__)
        await ctx.log(f"{definition.stage} stage failed: internal error ({type(exc).__name__})", LogLevel.ERROR)
        raise RuntimeError(f"{definition.stage} stage failed: internal error") from None


__all__ = ["AgentSpecRef", "INPUT_ARTIFACT", "OUTPUT_ARTIFACT", "PRECHECK_STAGE_STEPS", "Persisted",
           "RESPONSE_ARTIFACT", "STAGE_STEPS", "StageDefinition", "StageFailed", "StageModelRef", "StageOutputRef",
           "StagePayload", "StageResult", "StageRunContext", "StageServices", "authorize", "dispatch_boundary",
           "load_stage_run", "persist", "record_failure", "register_outputs", "run_stage", "stage_outputs",
           "step_hashes", "step_names", "write_artifact"]
