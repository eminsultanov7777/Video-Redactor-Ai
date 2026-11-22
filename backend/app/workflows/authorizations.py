"""Single-use paid-use authorizations (M3.1 spec §5.2, §5.4).

``create`` runs in one ``BEGIN IMMEDIATE`` transaction and fails closed: the flag must be on, the run must be live
and at the requested stage, the project must be explicitly opted in to cloud processing (read inside the same
transaction), the acknowledgement must be the current version and the model must be enabled and ``available``
(OpenRouter models are ``unknown`` and therefore refused, spec B3). Nothing is inserted when any check fails.

The transitions are compare-and-set updates whose ``WHERE`` names the expected status, so each succeeds at most
once; the database trigger additionally refuses every transition outside ``granted → consumed → dispatched`` and
``granted/consumed → revoked``. ``consume`` and ``dispatch`` take the caller's write session: they are the worker
steps of M3.1-C (no worker code calls them yet). Expiry is evaluated here, at use time; reads never write it.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select, update

from app.db.engine import Database
from app.db.models import (
    PRIVACY_CLASSES, STAGE_PURPOSES, AIModel, AIProvider, AIRunAuthorization, Project, WorkflowRun, utc_now,
)
from app.research.common import ResearchConflictError, ResearchNotFoundError, ResearchValidationError, new_public_id
from app.storage.paths import DataLayout
from app.workflows.cloud import ACKNOWLEDGEMENT_VERSION, CONFIDENTIAL_MESSAGE, cloud_allowed
from app.workflows.state import derive_run_state

AUTHORIZATION_TTL = timedelta(minutes=15)
DISABLED_MESSAGE = "AI workflows are disabled in this release"
CANCELLATION_NOTICE = "Cancelling does not prevent billing for a request that was already sent to the provider."


class WorkflowsDisabledError(ResearchConflictError):
    """``STUDIO_ENABLE_AI_WORKFLOWS`` is off."""


@dataclass(frozen=True)
class AuthorizationView:
    id: str
    workflow_run_id: str
    stage: str
    provider_id: str
    model_id: str
    purpose: str
    privacy_class: str
    acknowledgement_version: str
    max_attempts: int
    cost_status: str
    price_snapshot: dict | None
    status: str
    created_at: datetime
    expires_at: datetime
    consumed_at: datetime | None
    dispatched_at: datetime | None
    revoked_at: datetime | None
    revoked_reason: str | None


def authorization_view(row: AIRunAuthorization, run_public_id: str) -> AuthorizationView:
    return AuthorizationView(
        id=row.public_id, workflow_run_id=run_public_id, stage=row.stage, provider_id=row.model_provider_id,
        model_id=row.model_id, purpose=row.purpose, privacy_class=row.privacy_class,
        acknowledgement_version=row.acknowledgement_version, max_attempts=row.max_attempts,
        cost_status=row.cost_status, price_snapshot=json.loads(row.price_snapshot_json) if row.price_snapshot_json
        else None, status=row.status, created_at=row.created_at, expires_at=row.expires_at,
        consumed_at=row.consumed_at, dispatched_at=row.dispatched_at, revoked_at=row.revoked_at,
        revoked_reason=row.revoked_reason)


def disclosure_text(view: AuthorizationView, provider_name: str) -> str:
    cost = ("Cost: unknown (prices are not configured; the provider may charge)." if view.cost_status == "unknown"
            else "Cost: estimated from the configured price snapshot; the provider's bill is authoritative.")
    return (f"One {view.stage} request (at most {view.max_attempts} attempt, no automatic retry or fallback) to "
            f"{provider_name} model {view.model_id} for {view.purpose}. Privacy: {view.privacy_class} "
            f"(acknowledgement {view.acknowledgement_version}); extracted source text, claims, plan and script may "
            f"leave this computer. {cost} {CANCELLATION_NOTICE} This authorization expires at "
            f"{view.expires_at.isoformat()} and can be used once.")


def require_enabled(enabled: bool) -> None:
    if not enabled:
        raise WorkflowsDisabledError(DISABLED_MESSAGE)


class AuthorizationService:
    def __init__(self, database: Database, layout: DataLayout, *, enabled: bool,
                 clock: Callable[[], datetime] = utc_now, id_factory: Callable[[], str] = new_public_id) -> None:
        self.database = database
        self.layout = layout
        self.enabled = enabled
        self.clock = clock
        self.id_factory = id_factory

    def create(self, run_public_id: str, *, stage: str, provider_id: str, model_id: str, privacy_class: str,
               acknowledgement_version: str) -> tuple[AuthorizationView, str]:
        require_enabled(self.enabled)
        if stage not in STAGE_PURPOSES:
            raise ResearchValidationError("stage is not supported")
        if privacy_class not in PRIVACY_CLASSES:
            raise ResearchValidationError("privacy_class is not supported")
        now = self.clock()
        with self.database.write() as session:
            found = session.execute(select(WorkflowRun, Project).join(Project, Project.id == WorkflowRun.project_id)
                                    .where(WorkflowRun.public_id == run_public_id)).first()
            if found is None:
                raise ResearchNotFoundError("workflow run not found")
            run, project = found
            if project.status != "active":
                raise ResearchConflictError("the project is archived")
            if not cloud_allowed(project):  # read inside this write transaction; fail closed
                raise ResearchConflictError(CONFIDENTIAL_MESSAGE)
            if acknowledgement_version != ACKNOWLEDGEMENT_VERSION or \
                    project.cloud_opt_in_version != ACKNOWLEDGEMENT_VERSION:
                raise ResearchConflictError("the cloud-processing acknowledgement is not the current version")
            state = derive_run_state(session, run, self.layout)
            if state.next_allowed_stage != stage:
                raise ResearchConflictError(
                    f"the workflow run is {state.state}; the {stage} stage cannot be authorized now"
                    + (": " + "; ".join(state.stale_reasons) if state.stale_reasons else ""))
            model = session.execute(select(AIModel, AIProvider).join(AIProvider, AIProvider.id == AIModel.provider_id)
                                    .where(AIModel.id == model_id, AIProvider.id == provider_id)).first()
            if model is None or not model[0].enabled or not model[1].enabled:
                raise ResearchConflictError("the model is not configured or not enabled")
            if model[0].availability != "available":
                raise ResearchConflictError("the model is not available; run a model check first")
            cost_status, snapshot = "unknown", None
            if model[0].price_currency is not None:
                cost_status = "price_snapshot"
                snapshot = json.dumps({
                    "currency": model[0].price_currency,
                    "input_nano_units_per_million": model[0].input_price_nano_units_per_million,
                    "output_nano_units_per_million": model[0].output_price_nano_units_per_million,
                    "cached_input_nano_units_per_million": model[0].cached_input_price_nano_units_per_million,
                    "source": model[0].price_source}, sort_keys=True)
            row = AIRunAuthorization(
                public_id=self.id_factory(), project_id=project.id, run_id=run.id, stage=stage,
                model_provider_id=provider_id, model_id=model_id, purpose=STAGE_PURPOSES[stage],
                privacy_class=privacy_class, acknowledgement_version=acknowledgement_version, max_attempts=1,
                cost_status=cost_status, price_snapshot_json=snapshot, status="granted", created_at=now,
                expires_at=now + AUTHORIZATION_TTL)
            session.add(row)
            session.flush()
            view = authorization_view(row, run.public_id)
            return view, disclosure_text(view, provider_id)

    def get(self, authorization_public_id: str) -> AuthorizationView:
        with self.database.read() as session:
            found = session.execute(select(AIRunAuthorization, WorkflowRun.public_id)
                                    .join(WorkflowRun, WorkflowRun.id == AIRunAuthorization.run_id)
                                    .where(AIRunAuthorization.public_id == authorization_public_id)).first()
            if found is None:
                raise ResearchNotFoundError("authorization not found")
            return authorization_view(found[0], found[1])


# --------------------------------------------------------------------------- compare-and-set transitions

class AuthorizationStateError(ResearchConflictError):
    def __init__(self, category: str, message: str) -> None:
        super().__init__(message)
        self.category = category


def _transition(session, authorization_id: int, *, expected: str, job_id: str | None, values: dict) -> bool:
    query = update(AIRunAuthorization).where(AIRunAuthorization.id == authorization_id,
                                             AIRunAuthorization.status == expected)
    if job_id is not None and expected == "consumed":
        query = query.where(AIRunAuthorization.consumed_by_job_id == job_id)
    return session.execute(query.values(**values).execution_options(synchronize_session=False)).rowcount == 1


def consume(session, authorization: AIRunAuthorization, *, job_id: str, now: datetime) -> None:
    """Worker step ``1-authorize``: ``granted → consumed`` by this job, re-checking confidentiality in the same
    transaction. A confidential project revokes the authorization instead (spec §5.3.1 rule 2)."""
    project = session.get(Project, authorization.project_id)
    if authorization.status == "consumed" and authorization.consumed_by_job_id == job_id:
        return  # resume of the same job
    if not cloud_allowed(project):
        _transition(session, authorization.id, expected="granted", job_id=None,
                    values={"status": "revoked", "revoked_at": now, "revoked_reason": "project_confidential"})
        raise AuthorizationStateError("project_confidential", CONFIDENTIAL_MESSAGE)
    if authorization.status != "granted":
        category = "authorization_revoked" if authorization.status == "revoked" else "authorization_consumed"
        raise AuthorizationStateError(category, f"the authorization is {authorization.status}")
    if now >= authorization.expires_at:
        raise AuthorizationStateError("authorization_invalid", "the authorization has expired")
    if not _transition(session, authorization.id, expected="granted", job_id=None,
                       values={"status": "consumed", "consumed_by_job_id": job_id, "consumed_at": now}):
        raise AuthorizationStateError("authorization_consumed", "the authorization was used concurrently")


def dispatch(session, authorization: AIRunAuthorization, *, job_id: str, now: datetime) -> None:
    """The dispatch boundary (phase A, spec §5.4): ``consumed → dispatched`` for this job only, after re-reading the
    project's opt-in in the same ``BEGIN IMMEDIATE`` transaction. The caller commits and only then calls the
    gateway."""
    project = session.get(Project, authorization.project_id)
    if not cloud_allowed(project):
        _transition(session, authorization.id, expected="consumed", job_id=job_id,
                    values={"status": "revoked", "revoked_at": now,
                            "revoked_reason": "project_confidential_at_dispatch"})
        raise AuthorizationStateError("project_confidential", CONFIDENTIAL_MESSAGE)
    if authorization.status != "consumed" or authorization.consumed_by_job_id != job_id:
        category = "authorization_revoked" if authorization.status == "revoked" else "authorization_consumed"
        raise AuthorizationStateError(category, f"the authorization is {authorization.status} and cannot dispatch")
    if not _transition(session, authorization.id, expected="consumed", job_id=job_id,
                       values={"status": "dispatched", "dispatched_at": now}):
        raise AuthorizationStateError("authorization_revoked", "the authorization changed concurrently")


__all__ = ["AUTHORIZATION_TTL", "AuthorizationService", "AuthorizationStateError", "AuthorizationView",
           "DISABLED_MESSAGE", "WorkflowsDisabledError", "authorization_view", "consume", "disclosure_text",
           "dispatch", "require_enabled"]
