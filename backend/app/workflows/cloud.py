"""Project cloud-processing opt-in and its fail-closed checks (M3.1 spec §5.3.1, §5.4).

Every project is confidential until the user explicitly opts it in with the current acknowledgement version. Only the
two actions here change ``projects.confidential``; ``PATCH /projects`` cannot. Disabling is effective immediately: in
the same ``BEGIN IMMEDIATE`` transaction it revokes every ``granted`` and ``consumed`` authorization of the project and
reports the ``dispatched`` ones, which are beyond recall.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select, update

from app.db.engine import Database
from app.db.models import AIRunAuthorization, AIUsage, Project, WorkflowStageRun, utc_now
from app.projects.service import ProjectView, _view as project_view
from app.research.common import ResearchConflictError, ResearchNotFoundError

ACKNOWLEDGEMENT_VERSION = "cloud-processing-v1"
ACKNOWLEDGEMENT_TEXT = (
    "Cloud AI processing sends this project's content to the selected third-party AI provider: the extracted text of "
    "the sources you choose, the research claims, the content plan and the script. The provider processes it on its "
    "own servers under its own terms, and may charge for each request; the cost is unknown unless prices are "
    "configured. A request that has already been sent cannot be recalled, and cancelling it does not prevent "
    "billing. Nothing is sent until you authorize each individual AI request. You can turn cloud processing off at "
    "any time; requests already authorized for dispatch cannot be recalled.")
REVOKED_BY_DISABLE = "cloud_processing_disabled"
CONFIDENTIAL_MESSAGE = "project is confidential; cloud processing is not allowed"


def cloud_allowed(project: Project) -> bool:
    """Fail closed: only an explicit, internally consistent opt-in allows cloud processing."""
    return (project.confidential == 0 and project.cloud_opt_in_version is not None
            and project.cloud_opt_in_at is not None)


def provider_contact(session, job_id: str) -> str:
    """Derived from the stage run's ledger row (written by the gateway before the adapter sends anything)."""
    outcomes = list(session.scalars(select(AIUsage.outcome).where(AIUsage.job_id == job_id)))
    if not outcomes:
        return "not_contacted"
    if all(outcome == "succeeded" for outcome in outcomes):
        return "contacted"
    return "possibly_contacted"


@dataclass(frozen=True)
class AlreadyDispatched:
    authorization_id: str
    stage_run_id: str | None
    dispatched_at: datetime
    provider_contact: str


@dataclass(frozen=True)
class DisableResult:
    project: ProjectView
    revoked_authorization_ids: list[str]
    already_dispatched: list[AlreadyDispatched]


class CloudProcessingService:
    def __init__(self, database: Database, *, clock: Callable[[], datetime] = utc_now) -> None:
        self.database = database
        self.clock = clock

    @staticmethod
    def _project(session, public_id: str) -> Project:
        row = session.scalars(select(Project).where(Project.public_id == public_id)).first()
        if row is None:
            raise ResearchNotFoundError("project not found")
        return row

    @staticmethod
    def _check_version(row: Project, expected_version: int) -> None:
        if row.status != "active":
            raise ResearchConflictError("cloud processing can only be changed for an active project")
        if row.version != expected_version:
            raise ResearchConflictError(
                f"project changed since it was read (version {row.version}, expected {expected_version})")

    def enable(self, project_public_id: str, *, expected_version: int, acknowledgement_version: str) -> ProjectView:
        if acknowledgement_version != ACKNOWLEDGEMENT_VERSION:
            raise ResearchConflictError("acknowledgement_version is not the current cloud-processing acknowledgement")
        now = self.clock()
        with self.database.write() as session:
            row = self._project(session, project_public_id)
            self._check_version(row, expected_version)
            result = session.execute(
                update(Project).where(Project.id == row.id, Project.version == expected_version)
                .values(confidential=0, cloud_opt_in_version=ACKNOWLEDGEMENT_VERSION, cloud_opt_in_at=now,
                        version=Project.version + 1, updated_at=now)
                .execution_options(synchronize_session=False))
            if result.rowcount != 1:  # pragma: no cover - BEGIN IMMEDIATE makes this unreachable
                raise ResearchConflictError("project changed concurrently")
            session.expire(row)
            return project_view(session.get(Project, row.id))

    def disable(self, project_public_id: str, *, expected_version: int) -> DisableResult:
        now = self.clock()
        with self.database.write() as session:
            row = self._project(session, project_public_id)
            self._check_version(row, expected_version)
            session.execute(
                update(Project).where(Project.id == row.id, Project.version == expected_version)
                .values(confidential=1, cloud_opt_in_version=None, cloud_opt_in_at=None,
                        version=Project.version + 1, updated_at=now)
                .execution_options(synchronize_session=False))
            pending = list(session.scalars(select(AIRunAuthorization).where(
                AIRunAuthorization.project_id == row.id, AIRunAuthorization.status.in_(("granted", "consumed")))
                .order_by(AIRunAuthorization.id)))
            revoked = []
            for authorization in pending:
                changed = session.execute(
                    update(AIRunAuthorization)
                    .where(AIRunAuthorization.id == authorization.id,
                           AIRunAuthorization.status == authorization.status)
                    .values(status="revoked", revoked_at=now, revoked_reason=REVOKED_BY_DISABLE)
                    .execution_options(synchronize_session=False)).rowcount
                if changed == 1:
                    revoked.append(authorization.public_id)
            dispatched = session.execute(
                select(AIRunAuthorization, WorkflowStageRun)
                .outerjoin(WorkflowStageRun, WorkflowStageRun.authorization_id == AIRunAuthorization.id)
                .where(AIRunAuthorization.project_id == row.id, AIRunAuthorization.status == "dispatched")
                .order_by(AIRunAuthorization.id)).all()
            already = [AlreadyDispatched(
                authorization.public_id, stage_run.public_id if stage_run else None, authorization.dispatched_at,
                provider_contact(session, authorization.consumed_by_job_id) if authorization.consumed_by_job_id
                else "not_contacted") for authorization, stage_run in dispatched]
            session.expire(row)
            return DisableResult(project_view(session.get(Project, row.id)), revoked, already)


__all__ = ["ACKNOWLEDGEMENT_TEXT", "ACKNOWLEDGEMENT_VERSION", "AlreadyDispatched", "CONFIDENTIAL_MESSAGE",
           "CloudProcessingService", "DisableResult", "REVOKED_BY_DISABLE", "cloud_allowed", "provider_contact"]
