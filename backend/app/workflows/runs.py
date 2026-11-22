"""Workflow runs and stage runs (M3.1 spec §1, §1.2, §12).

* ``create_run`` inserts the run and its research package in one transaction (idempotent with a key).
* Every read uses ``Database.read()`` and only computes: the run state (``derive_run_state``), stage-run statuses
  (from the joined job), ``provider_contact`` and the ledger summary. Nothing is written, enqueued or repaired.
* ``start_stage`` is the single writer of a stage run. It is refused with ``409`` while ``STUDIO_ENABLE_AI_WORKFLOWS``
  is off, and with ``409 stage handler not available`` while the stage's job type is not registered (in M3.1-C only
  ``ai.workflow.research`` exists, and only while the flag is on). The ``agent_spec`` must name the stage's current
  AgentSpec with its exact hash (spec §6, otherwise ``409``). For the Research stage the prompt is then rendered as a
  read-only dry run with the placeholder nonce (spec §10.1 step 5): an oversized request is refused with ``422
  input_too_large`` or ``422 too_many_messages`` before any authorization is touched or any job is queued. Behind
  those checks, one ``BEGIN IMMEDIATE`` transaction derives the run state, checks the gate, input freshness and the
  authorization, then inserts the job with ``JobQueue.enqueue_in`` and the stage run that links it, so neither can be
  committed without the other.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import and_, func, or_, select, update

from app.db.engine import Database
from app.db.models import (
    PROJECT_FORMATS, SNAPSHOT_TEXT_TYPES, STAGE_PURPOSES, AIRunAuthorization, AIUsage, ContentPlan,
    ContentPlanVersion, Job, Project, ResearchPackage, ResearchPackageVersion, ScriptVersion, Source, SourceSnapshot,
    WorkflowRun, WorkflowStageOutput, WorkflowStageRun, utc_now,
)
from app.jobs.queue import JobQueue
from app.jobs.runtime import HandlerRegistry
from app.research.common import (
    ResearchConflictError, ResearchNotFoundError, ResearchValidationError, SnapshotIntegrityError, canonical_sha256,
    clean_text, new_public_id, reject_credentials,
)
from app.research.packages import package_version_review
from app.research.plans import plan_version_review
from app.research.sources import latest_snapshot_version
from app.storage.paths import DataLayout
from app.workflows.agentspec import AgentSpec, AgentSpecError, AgentSpecRegistry, default_registry
from app.workflows.authorizations import AuthorizationView, authorization_view, require_enabled
from app.workflows.cloud import CONFIDENTIAL_MESSAGE, cloud_allowed, provider_contact
from app.workflows.extract_html import ExtractionError
from app.workflows.render import PromptInputTooLargeError, PromptRenderError, PromptTooManyMessagesError
from app.workflows.stages import STAGE_STEPS, step_hashes
from app.workflows.state import (
    RunState, derive_run_state, derived_error_category, script_version_review, sort_outputs, stage_run_status,
)

MAX_SOURCES = 20
_SPEC_ID = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def job_type_for(stage: str) -> str:
    return f"ai.workflow.{stage}"


# --------------------------------------------------------------------------- views

@dataclass(frozen=True)
class OutputView:
    kind: str
    id: str
    content_sha256: str


@dataclass(frozen=True)
class StageRunView:
    id: str
    workflow_run_id: str
    stage: str
    attempt: int
    status: str
    job_id: str
    error_category: str | None
    agent_spec: dict
    model: dict
    input_refs: dict
    generate_on_blocking: bool | None
    created_at: datetime
    authorization: AuthorizationView
    provider_contact: str
    ledger_attempt_ids: list[str]
    #: Recorded hashes of ``input.json`` and ``output.json`` (job steps); never the files or their paths.
    input_sha256: str | None
    validated_output_sha256: str | None
    outputs: list[OutputView]
    deterministic_report: OutputView | None
    agent_report: OutputView | None


@dataclass(frozen=True)
class LedgerTotal:
    currency: str | None
    cost_nano_units: int | None


@dataclass(frozen=True)
class LedgerSummary:
    attempts: int
    unknown_cost_attempts: int
    totals: list[LedgerTotal]


@dataclass(frozen=True)
class RunView:
    id: str
    project_id: str
    topic: str
    format: str
    research_package_id: str
    version: int
    created_at: datetime
    abandoned_at: datetime | None
    state: str
    failed_stage: str | None
    error_category: str | None
    stale_reasons: list[str]
    next_allowed_stage: str | None
    warnings: list[str]


@dataclass(frozen=True)
class RunDetailView(RunView):
    stage_runs: list[StageRunView]
    ledger: LedgerSummary


@dataclass(frozen=True)
class StartResult:
    stage_run: StageRunView
    job_id: str
    created: bool


def _run_view(run: WorkflowRun, project: Project, package: ResearchPackage, state: RunState) -> RunView:
    return RunView(run.public_id, project.public_id, run.topic, run.format, package.public_id, run.version,
                   run.created_at, run.abandoned_at, state.state, state.failed_stage, state.error_category,
                   list(state.stale_reasons), state.next_allowed_stage, list(state.warnings))


def stage_run_view(session, stage_run: WorkflowStageRun) -> StageRunView:
    run = session.get(WorkflowRun, stage_run.run_id)
    job = session.get(Job, stage_run.job_id)
    authorization = session.get(AIRunAuthorization, stage_run.authorization_id)
    status = stage_run_status(job)
    outputs = [OutputView(row.kind, row.output_public_id, row.content_sha256) for row in sort_outputs(list(
        session.scalars(select(WorkflowStageOutput).where(WorkflowStageOutput.stage_run_id == stage_run.id))))]
    by_kind = {output.kind: output for output in outputs}
    is_factcheck = stage_run.stage == "factcheck"
    ledger = list(session.scalars(select(AIUsage.id).where(AIUsage.job_id == job.id).order_by(AIUsage.requested_at)))
    input_sha256, output_sha256 = step_hashes(session, job.id, STAGE_STEPS)
    return StageRunView(
        id=stage_run.public_id, workflow_run_id=run.public_id, stage=stage_run.stage, attempt=stage_run.attempt,
        status=status, job_id=job.id, error_category=derived_error_category(stage_run, status),
        agent_spec={"id": stage_run.agent_spec_id, "version": stage_run.agent_spec_version,
                    "sha256": stage_run.agent_spec_sha256},
        model={"provider_id": stage_run.model_provider_id, "model_id": stage_run.model_id},
        input_refs=json.loads(stage_run.input_refs_json),
        generate_on_blocking=None if stage_run.generate_on_blocking is None else bool(stage_run.generate_on_blocking),
        created_at=stage_run.created_at, authorization=authorization_view(authorization, run.public_id),
        provider_contact=provider_contact(session, job.id), ledger_attempt_ids=ledger, input_sha256=input_sha256,
        validated_output_sha256=output_sha256, outputs=outputs,
        deterministic_report=by_kind.get("fact_check_report.deterministic") if is_factcheck else None,
        agent_report=by_kind.get("fact_check_report.agent") if is_factcheck else None)


def ledger_summary(session, run: WorkflowRun) -> LedgerSummary:
    """Spec §5.1: a read over ``ai_usage`` by the stage runs' jobs, summed per currency. NULL cost stays unknown."""
    jobs = select(WorkflowStageRun.job_id).where(WorkflowStageRun.run_id == run.id)
    attempts = session.scalar(select(func.count()).select_from(AIUsage).where(AIUsage.job_id.in_(jobs))) or 0
    unknown = session.scalar(select(func.count()).select_from(AIUsage)
                             .where(AIUsage.job_id.in_(jobs), AIUsage.cost_nano_units.is_(None))) or 0
    totals = [LedgerTotal(currency, total) for currency, total in session.execute(
        select(AIUsage.currency, func.sum(AIUsage.cost_nano_units))
        .where(AIUsage.job_id.in_(jobs), AIUsage.cost_nano_units.is_not(None))
        .group_by(AIUsage.currency).order_by(AIUsage.currency))]
    return LedgerSummary(attempts, unknown, totals)


# --------------------------------------------------------------------------- service

class WorkflowService:
    def __init__(self, database: Database, layout: DataLayout, *, enabled: bool, queue: JobQueue | None = None,
                 registry: HandlerRegistry | None = None, clock: Callable[[], datetime] = utc_now,
                 id_factory: Callable[[], str] = new_public_id,
                 agent_specs: Callable[[], AgentSpecRegistry] = default_registry) -> None:
        self.database = database
        self.layout = layout
        self.enabled = enabled
        self.queue = queue
        self.registry = registry
        self.agent_specs = agent_specs
        self.clock = clock
        self.id_factory = id_factory

    @staticmethod
    def _project(session, project_public_id: str) -> Project:
        row = session.scalars(select(Project).where(Project.public_id == project_public_id)).first()
        if row is None:
            raise ResearchNotFoundError("project not found")
        return row

    @staticmethod
    def _run(session, run_public_id: str) -> tuple[WorkflowRun, Project, ResearchPackage]:
        found = session.execute(select(WorkflowRun, Project, ResearchPackage)
                                .join(Project, Project.id == WorkflowRun.project_id)
                                .join(ResearchPackage, ResearchPackage.id == WorkflowRun.research_package_id)
                                .where(WorkflowRun.public_id == run_public_id)).first()
        if found is None:
            raise ResearchNotFoundError("workflow run not found")
        return found[0], found[1], found[2]

    # ------------------------------------------------------------------ runs

    def create_run(self, project_public_id: str, *, topic: str, format: str,
                   idempotency_key: str | None = None) -> tuple[RunView, bool]:
        topic = clean_text("topic", topic, required=True, maximum=500)  # type: ignore[assignment]
        reject_credentials({"topic": topic})
        if format not in PROJECT_FORMATS:
            raise ResearchValidationError("format is not supported")
        digest = None if idempotency_key is None else canonical_sha256(
            {"project": project_public_id, "topic": topic, "format": format})
        now = self.clock()
        with self.database.write() as session:
            if idempotency_key is not None:
                existing = session.scalars(select(WorkflowRun)
                                           .where(WorkflowRun.idempotency_key == idempotency_key)).first()
                if existing is not None:
                    if existing.request_sha256 != digest:
                        raise ResearchConflictError("this idempotency key was already used for a different run")
                    run, project, package = self._run(session, existing.public_id)
                    return _run_view(run, project, package, derive_run_state(session, run, self.layout)), False
            project = self._project(session, project_public_id)
            if project.status != "active":
                raise ResearchConflictError("workflow runs cannot be created in an archived project")
            package = ResearchPackage(public_id=self.id_factory(), project_id=project.id, title=topic[:300],
                                      created_at=now)
            session.add(package)
            session.flush()
            run = WorkflowRun(public_id=self.id_factory(), project_id=project.id, topic=topic, format=format,
                              research_package_id=package.id, version=1, created_at=now, abandoned_at=None,
                              idempotency_key=idempotency_key, request_sha256=digest)
            session.add(run)
            session.flush()
            return _run_view(run, project, package, derive_run_state(session, run, self.layout)), True

    def list_runs(self, project_public_id: str, *, limit: int = 50,
                  after: tuple[datetime, str] | None = None) -> tuple[list[RunView], tuple[datetime, str] | None]:
        if not 1 <= limit <= 200:
            raise ResearchValidationError("limit must be between 1 and 200")
        with self.database.read() as session:
            project = self._project(session, project_public_id)
            query = (select(WorkflowRun, ResearchPackage)
                     .join(ResearchPackage, ResearchPackage.id == WorkflowRun.research_package_id)
                     .where(WorkflowRun.project_id == project.id)
                     .order_by(WorkflowRun.created_at.desc(), WorkflowRun.public_id.desc()).limit(limit + 1))
            if after is not None:
                query = query.where(or_(WorkflowRun.created_at < after[0],
                                        and_(WorkflowRun.created_at == after[0], WorkflowRun.public_id < after[1])))
            rows = session.execute(query).all()
            more = len(rows) > limit
            rows = rows[:limit]
            views = [_run_view(run, project, package, derive_run_state(session, run, self.layout)) for run, package in rows]
            return views, ((rows[-1][0].created_at, rows[-1][0].public_id) if more else None)

    def get_run(self, run_public_id: str) -> RunDetailView:
        with self.database.read() as session:
            run, project, package = self._run(session, run_public_id)
            stage_runs = list(session.scalars(select(WorkflowStageRun).where(WorkflowStageRun.run_id == run.id)
                                              .order_by(WorkflowStageRun.id)))
            return RunDetailView(**vars(_run_view(run, project, package, derive_run_state(session, run, self.layout))),
                                 stage_runs=[stage_run_view(session, row) for row in stage_runs],
                                 ledger=ledger_summary(session, run))

    def get_stage_run(self, stage_run_public_id: str) -> StageRunView:
        with self.database.read() as session:
            row = session.scalars(select(WorkflowStageRun)
                                  .where(WorkflowStageRun.public_id == stage_run_public_id)).first()
            if row is None:
                raise ResearchNotFoundError("workflow stage run not found")
            return stage_run_view(session, row)

    def abandon(self, run_public_id: str, *, expected_version: int) -> RunView:
        """Explicit and final; nothing is deleted. A running job is not cancelled here (use the job cancel route)."""
        now = self.clock()
        with self.database.write() as session:
            run, project, package = self._run(session, run_public_id)
            if run.abandoned_at is not None:
                raise ResearchConflictError("the workflow run is already abandoned")
            if run.version != expected_version:
                raise ResearchConflictError(
                    f"workflow run changed since it was read (version {run.version}, expected {expected_version})")
            session.execute(update(WorkflowRun).where(WorkflowRun.id == run.id, WorkflowRun.version == expected_version)
                            .values(abandoned_at=now, version=WorkflowRun.version + 1)
                            .execution_options(synchronize_session=False))
            session.expire(run)
            run = session.get(WorkflowRun, run.id)
            return _run_view(run, project, package, derive_run_state(session, run, self.layout))

    # ------------------------------------------------------------------ stage start

    def start_stage(self, run_public_id: str, stage: str, *, authorization_id: str, agent_spec: dict,
                    inputs: dict, generate_on_blocking: bool | None = None,
                    idempotency_key: str | None = None) -> StartResult:
        require_enabled(self.enabled)
        if stage not in STAGE_PURPOSES:
            raise ResearchValidationError("stage is not supported")
        job_type = job_type_for(stage)
        if self.registry is None or self.queue is None or self.registry.get(job_type) is None:
            raise ResearchConflictError("stage handler not available in this release")
        _check_agent_spec(agent_spec)
        if (stage == "factcheck") != (generate_on_blocking is not None):
            raise ResearchValidationError("generate_on_blocking applies to the factcheck stage only")
        spec = self._current_spec(stage, agent_spec)
        if stage == "research":
            self._dry_render_research(run_public_id, inputs, spec, idempotency_key)
        digest = None if idempotency_key is None else canonical_sha256(
            {"run": run_public_id, "stage": stage, "authorization": authorization_id, "agent_spec": agent_spec,
             "inputs": inputs, "generate_on_blocking": generate_on_blocking})
        now = self.clock()
        with self.database.write() as session:
            if idempotency_key is not None:
                existing = session.scalars(select(WorkflowStageRun)
                                           .where(WorkflowStageRun.idempotency_key == idempotency_key)).first()
                if existing is not None:
                    if existing.request_sha256 != digest:
                        raise ResearchConflictError("this idempotency key was already used for a different start")
                    return StartResult(stage_run_view(session, existing), existing.job_id, False)
            run, project, _package = self._run(session, run_public_id)
            if project.status != "active":
                raise ResearchConflictError("the project is archived")
            state = derive_run_state(session, run, self.layout)
            if state.state.endswith("_running"):
                raise ResearchConflictError("a stage is already running for this workflow run")
            if state.next_allowed_stage != stage:
                raise ResearchConflictError(
                    f"the workflow run is {state.state}; the {stage} stage cannot start now"
                    + (": " + "; ".join(state.stale_reasons) if state.stale_reasons else ""))
            authorization = self._usable_authorization(session, authorization_id, run, project, stage, now)
            input_refs = _validate_inputs(session, run, project, stage, inputs, self.layout)
            attempt = (session.scalar(select(func.max(WorkflowStageRun.attempt))
                                      .where(WorkflowStageRun.run_id == run.id, WorkflowStageRun.stage == stage))
                       or 0) + 1
            stage_run_public_id = self.id_factory()
            # The authorization's public ID travels as ``paid_use_grant_id``: the M1 payload filter refuses every key
            # containing "authorization" (it guards against HTTP credentials), and it is not weakened for this.
            payload = {"workflow_run_id": run.public_id, "stage_run_id": stage_run_public_id,
                       "paid_use_grant_id": authorization.public_id,
                       "agent_spec": {"id": agent_spec["id"], "version": agent_spec["version"],
                                      "sha256": agent_spec["sha256"]},
                       "model": {"provider_id": authorization.model_provider_id,
                                 "model_id": authorization.model_id}}
            job = self.registry.enqueue_in(session, self.queue, job_type, payload, project_id=project.id)
            row = WorkflowStageRun(
                public_id=stage_run_public_id, run_id=run.id, stage=stage, attempt=attempt, job_id=job.id,
                authorization_id=authorization.id, agent_spec_id=agent_spec["id"],
                agent_spec_version=agent_spec["version"], agent_spec_sha256=agent_spec["sha256"],
                model_provider_id=authorization.model_provider_id, model_id=authorization.model_id,
                input_refs_json=json.dumps(input_refs, sort_keys=True),
                generate_on_blocking=None if generate_on_blocking is None else int(generate_on_blocking),
                idempotency_key=idempotency_key, request_sha256=digest, created_at=now, error_category=None)
            session.add(row)
            session.flush()
            return StartResult(stage_run_view(session, row), job.id, True)

    def _current_spec(self, stage: str, agent_spec: dict) -> AgentSpec:
        """Spec §6: a stage start must name the stage's current AgentSpec version and its exact hash."""
        try:
            registry = self.agent_specs()
            spec = registry.resolve(agent_spec["id"], agent_spec["version"], agent_spec["sha256"])
            current = registry.latest(stage)
        except AgentSpecError:
            raise ResearchConflictError("agent_spec does not name a current AgentSpec with its exact hash") from None
        if spec.id != stage or spec.version != current.version:
            raise ResearchConflictError(f"agent_spec must be the current {stage} AgentSpec (version {current.version})")
        return spec

    def _dry_render_research(self, run_public_id: str, inputs: dict, spec: AgentSpec,
                             idempotency_key: str | None) -> None:
        """Spec §10.1 step 5, read-only: refuse an oversized prompt before any authorization or job is touched."""
        from app.workflows.research_stage import SourceProblem, dry_render

        with self.database.read() as session:
            if idempotency_key is not None and session.scalar(
                    select(WorkflowStageRun.id).where(WorkflowStageRun.idempotency_key == idempotency_key)):
                return  # a replay: the write transaction returns (or refuses) the existing stage run
            run, project, _package = self._run(session, run_public_id)
            snapshot_ids = inputs.get("snapshot_ids") if set(inputs) == {"snapshot_ids"} else None
            try:
                dry_render(session, self.layout, project_id=project.id, topic=run.topic,
                           snapshot_ids=snapshot_ids, spec=spec)  # type: ignore[arg-type]
            except SourceProblem as problem:
                if problem.code in ("restricted", "not_latest"):
                    raise ResearchConflictError(str(problem)) from None
                raise ResearchValidationError(str(problem)) from None
            except SnapshotIntegrityError:
                raise ResearchConflictError("a source snapshot fails its integrity check") from None
            except (ExtractionError, UnicodeDecodeError):
                raise ResearchValidationError("input_invalid: a source cannot be read as UTF-8 text") from None
            except PromptTooManyMessagesError as error:
                raise ResearchValidationError(
                    f"too_many_messages: the sources need at least {error.actual} messages (limit {error.limit}); "
                    "choose fewer or smaller sources") from None
            except PromptInputTooLargeError as error:
                raise ResearchValidationError(
                    f"input_too_large ({error.actual} > {error.limit} for {error.what}); "
                    "choose fewer or smaller sources") from None
            except PromptRenderError:
                raise ResearchValidationError("input_invalid: the prompt cannot be rendered") from None

    @staticmethod
    def _usable_authorization(session, authorization_id: str, run: WorkflowRun, project: Project, stage: str,
                              now: datetime) -> AIRunAuthorization:
        row = session.scalars(select(AIRunAuthorization)
                              .where(AIRunAuthorization.public_id == authorization_id)).first()
        if row is None or row.run_id != run.id:
            raise ResearchConflictError("the authorization does not belong to this workflow run")
        if row.stage != stage:
            raise ResearchConflictError("the authorization is for a different stage")
        if row.status != "granted":
            raise ResearchConflictError(f"the authorization is {row.status}; authorizations are single-use")
        if now >= row.expires_at:
            raise ResearchConflictError("the authorization has expired")
        if session.scalar(select(WorkflowStageRun.id).where(WorkflowStageRun.authorization_id == row.id)):
            raise ResearchConflictError("the authorization is already linked to a stage run")
        if not cloud_allowed(project):
            raise ResearchConflictError(CONFIDENTIAL_MESSAGE)
        return row


def _check_agent_spec(agent_spec: dict) -> None:
    """The ``{id, version, sha256}`` format; :meth:`WorkflowService._current_spec` then checks the registry."""
    if not isinstance(agent_spec, dict) or set(agent_spec) != {"id", "version", "sha256"} \
            or not isinstance(agent_spec["id"], str) or not _SPEC_ID.match(agent_spec["id"]) \
            or not isinstance(agent_spec["version"], int) or isinstance(agent_spec["version"], bool) \
            or agent_spec["version"] < 1 or not isinstance(agent_spec["sha256"], str) \
            or not _SHA256.match(agent_spec["sha256"]):
        raise ResearchValidationError("agent_spec must be {id, version, sha256}")


def _validate_inputs(session, run: WorkflowRun, project: Project, stage: str, inputs: dict,
                     layout: DataLayout) -> dict:
    """Resolve the stage's inputs to public IDs and check their freshness (spec §3, §9)."""
    if stage == "research":
        snapshot_ids = inputs.get("snapshot_ids")
        if set(inputs) != {"snapshot_ids"} or not isinstance(snapshot_ids, list) \
                or not 1 <= len(snapshot_ids) <= MAX_SOURCES or len(set(snapshot_ids)) != len(snapshot_ids):
            raise ResearchValidationError(f"snapshot_ids must list 1 to {MAX_SOURCES} distinct snapshots")
        for snapshot_id in snapshot_ids:
            found = session.execute(select(SourceSnapshot, Source).join(Source, Source.id == SourceSnapshot.source_id)
                                    .where(SourceSnapshot.public_id == snapshot_id)).first()
            if found is None or found[1].project_id != project.id:
                raise ResearchValidationError("a snapshot does not exist in this project")
            snapshot, source = found
            if source.status != "active" or latest_snapshot_version(session, source.id) != snapshot.version:
                raise ResearchConflictError(f"snapshot {snapshot_id} is not the latest snapshot of an active source")
            if source.rights_status == "restricted":
                raise ResearchConflictError(f"snapshot {snapshot_id} belongs to a restricted source")
            if snapshot.content_type not in SNAPSHOT_TEXT_TYPES:
                raise ResearchValidationError("unsupported_source_type: PDF and image snapshots are not sent")
        return {"snapshot_ids": list(snapshot_ids)}
    if stage == "strategy":
        if set(inputs) - {"package_version_id", "brief"} or "package_version_id" not in inputs:
            raise ResearchValidationError("strategy inputs are {package_version_id, brief}")
        version = session.scalars(select(ResearchPackageVersion)
                                  .where(ResearchPackageVersion.public_id == inputs["package_version_id"])).first()
        if version is None or version.package_id != run.research_package_id:
            raise ResearchValidationError("the package version does not belong to this workflow run")
        review = package_version_review(session, version, layout)
        if review.state != "approved":
            raise ResearchConflictError(f"the package version is {review.state}: " + "; ".join(review.stale_reasons))
        brief = clean_text("brief", inputs.get("brief"), required=False, maximum=2000, multiline=True)
        reject_credentials({"brief": brief})
        return {"package_version_id": version.public_id, "brief": brief}
    if stage == "script":
        if set(inputs) != {"plan_version_id"}:
            raise ResearchValidationError("script inputs are {plan_version_id}")
        version = session.scalars(select(ContentPlanVersion)
                                  .where(ContentPlanVersion.public_id == inputs["plan_version_id"])).first()
        package_version = session.get(ResearchPackageVersion, version.package_version_id) if version else None
        plan = session.get(ContentPlan, version.plan_id) if version else None
        if version is None or package_version.package_id != run.research_package_id or plan.project_id != project.id:
            raise ResearchValidationError("the plan version does not belong to this workflow run")
        review = plan_version_review(session, version, layout)
        if review.state != "approved":
            raise ResearchConflictError(f"the plan version is {review.state}: " + "; ".join(review.stale_reasons))
        return {"plan_version_id": version.public_id}
    if set(inputs) != {"script_version_id"}:
        raise ResearchValidationError("factcheck inputs are {script_version_id}")
    version = session.scalars(select(ScriptVersion)
                              .where(ScriptVersion.public_id == inputs["script_version_id"])).first()
    plan_version = session.get(ContentPlanVersion, version.plan_version_id) if version else None
    package_version = session.get(ResearchPackageVersion, plan_version.package_version_id) if plan_version else None
    if version is None or package_version.package_id != run.research_package_id:
        raise ResearchValidationError("the script version does not belong to this workflow run")
    review = script_version_review(session, version, layout)
    if review.reasons:
        raise ResearchConflictError("the script version is stale: " + "; ".join(review.reasons))
    return {"script_version_id": version.public_id}


__all__ = ["LedgerSummary", "LedgerTotal", "OutputView", "RunDetailView", "RunView", "StageRunView", "StartResult",
           "WorkflowService", "job_type_for", "ledger_summary", "stage_run_view"]
