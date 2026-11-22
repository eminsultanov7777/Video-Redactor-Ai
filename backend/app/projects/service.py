"""Project lifecycle: create, list, detail, edit (rename and defaults), archive and unarchive.

There is deliberately no delete operation. Jobs and AI usage reference projects
with ``ON DELETE RESTRICT`` foreign keys, and archive is the only way to retire a
project; it is explicit, reversible and removes nothing.

Every change is a compare-and-set on ``version`` inside one short ``BEGIN
IMMEDIATE`` transaction, so a stale edit is refused instead of overwriting a
newer one. Archived projects are read-only until they are unarchived.

Identifiers: callers address a project by its **public ID** (``projects.public_id``,
a canonical UUID). The internal ``projects.id`` is the foreign key used by jobs and
AI usage; legacy values are arbitrary text, so it is resolved here and never taken
from a URL path or a pagination cursor.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from sqlalchemy import and_, func, or_, select, update

from app.db.engine import Database
from app.db.models import AIUsage, Job, Project, utc_now


class ProjectStatus(str, Enum):
    ACTIVE = "active"
    ARCHIVED = "archived"


class ProjectOrigin(str, Enum):
    USER = "user"
    LEGACY_UNRESOLVED = "legacy_unresolved"


class ProjectFormat(str, Enum):
    SHORT = "short"
    LONG_FORM = "long_form"


class ProjectNotFoundError(LookupError):
    """No project has this ID."""


class ProjectConflictError(RuntimeError):
    """The change is not allowed in the project's current state (stale version, archived, ...)."""


#: ``None`` means "leave unchanged"; :data:`CLEAR` sets an optional field to NULL.
class _Clear:
    def __repr__(self) -> str:
        return "CLEAR"


CLEAR = _Clear()


#: Fixed forever (also in migration 0006): changing it would change every public project ID.
PUBLIC_ID_NAMESPACE = uuid.UUID("d8facc00-dda0-4c7a-80fe-16d80ee2051d")


def public_id_for(internal_id: str) -> str:
    """The public ID is the UUIDv5 of the internal ID, so restores and migration replays reproduce it."""
    return str(uuid.uuid5(PUBLIC_ID_NAMESPACE, internal_id))


def public_ids_for_internal_ids(database: Database, internal_ids: list[str | None]) -> dict[str, str]:
    """Resolve stored attribution keys to public IDs for API output; never return raw legacy keys."""
    requested = {value for value in internal_ids if value is not None}
    if not requested:
        return {}
    with database.read() as session:
        rows = session.execute(
            select(Project.id, Project.public_id).where(Project.id.in_(requested))
        ).all()
    resolved = {internal_id: public_id for internal_id, public_id in rows}
    if resolved.keys() != requested:
        # A missing mapping means the DB invariants were violated. Fail closed instead of leaking the key.
        raise RuntimeError("project attribution could not be resolved")
    return resolved


@dataclass(frozen=True)
class ProjectView:
    #: Public ID (canonical UUID): the API resource ``id``. Not the foreign key.
    id: str
    #: Internal key referenced by ``jobs.project_id``/``ai_usage.project_id``. Never exposed as ``id``.
    internal_id: str
    name: str
    status: ProjectStatus
    origin: ProjectOrigin
    default_format: ProjectFormat | None
    default_language: str | None
    version: int
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None
    #: M3.1 cloud opt-in (migration 0008): confidential unless explicitly opted in. Changed only by the
    #: cloud-processing enable/disable actions (``app.workflows.cloud``), never by :meth:`ProjectService.update`.
    confidential: bool
    cloud_opt_in_version: str | None
    cloud_opt_in_at: datetime | None


@dataclass(frozen=True)
class ProjectDetail(ProjectView):
    job_count: int
    ai_usage_count: int


@dataclass(frozen=True)
class ProjectPage:
    projects: list[ProjectView]
    #: ``(created_at, public id)`` of the last project when more remain, else ``None``.
    next_after: tuple[datetime, str] | None


def _view(row: Project) -> ProjectView:
    return ProjectView(
        id=row.public_id, internal_id=row.id, name=row.name, status=ProjectStatus(row.status), origin=ProjectOrigin(row.origin),
        default_format=ProjectFormat(row.default_format) if row.default_format else None,
        default_language=row.default_language, version=row.version, created_at=row.created_at,
        updated_at=row.updated_at, archived_at=row.archived_at,
        # Fail closed: anything other than an explicit, consistent opt-in is reported as confidential.
        confidential=not (row.confidential == 0 and row.cloud_opt_in_version is not None
                          and row.cloud_opt_in_at is not None),
        cloud_opt_in_version=row.cloud_opt_in_version, cloud_opt_in_at=row.cloud_opt_in_at,
    )


def _by_public_id(session, public_id: str) -> Project:
    row = session.scalars(select(Project).where(Project.public_id == public_id)).first()
    if row is None:
        raise ProjectNotFoundError("project not found")
    return row


def new_project_id() -> str:
    return str(uuid.uuid4())


class ProjectService:
    def __init__(self, database: Database, *, clock: Callable[[], datetime] = utc_now,
                 id_factory: Callable[[], str] = new_project_id) -> None:
        self.database = database
        self.clock = clock
        self.id_factory = id_factory

    # ------------------------------------------------------------------ reads

    def list(self, *, status: ProjectStatus | None = None, limit: int = 50,
             after: tuple[datetime, str] | None = None) -> ProjectPage:
        """Newest first, paged by the unique ``(created_at, public_id)`` key so nothing is skipped or repeated."""
        if not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")
        query = select(Project).order_by(Project.created_at.desc(), Project.public_id.desc()).limit(limit + 1)
        if status is not None:
            query = query.where(Project.status == status.value)
        if after is not None:
            created_at, public_id = after
            query = query.where(or_(Project.created_at < created_at,
                                    and_(Project.created_at == created_at, Project.public_id < public_id)))
        with self.database.read() as session:
            rows = list(session.scalars(query))
        more = len(rows) > limit
        rows = rows[:limit]
        return ProjectPage(
            projects=[_view(row) for row in rows],
            next_after=(rows[-1].created_at, rows[-1].public_id) if more else None,
        )

    def get(self, public_id: str) -> ProjectDetail:
        with self.database.read() as session:
            row = _by_public_id(session, public_id)
            jobs = session.scalar(select(func.count()).select_from(Job).where(Job.project_id == row.id))
            usage = session.scalar(
                select(func.count()).select_from(AIUsage).where(AIUsage.project_id == row.id))
        return ProjectDetail(**vars(_view(row)), job_count=jobs or 0, ai_usage_count=usage or 0)

    # ------------------------------------------------------------------ writes

    def create(self, *, name: str, default_format: ProjectFormat | None = None,
               default_language: str | None = None) -> ProjectView:
        now = self.clock()
        internal_id = self.id_factory()
        row = Project(
            id=internal_id, public_id=public_id_for(internal_id), name=name, status=ProjectStatus.ACTIVE.value, origin=ProjectOrigin.USER.value,
            default_format=default_format.value if default_format else None, default_language=default_language,
            version=1, created_at=now, updated_at=now, archived_at=None,
            confidential=1, cloud_opt_in_version=None, cloud_opt_in_at=None,  # every new project is confidential
        )
        with self.database.write() as session:
            session.add(row)
        return _view(row)

    def update(self, public_id: str, *, expected_version: int, name: str | None = None,
               default_format: ProjectFormat | _Clear | None = None,
               default_language: str | _Clear | None = None) -> ProjectView:
        """Rename or change defaults. Refused for archived projects and stale versions."""
        values: dict[str, object] = {}
        if name is not None:
            values["name"] = name
        if default_format is not None:
            values["default_format"] = None if default_format is CLEAR else default_format.value  # type: ignore[union-attr]
        if default_language is not None:
            values["default_language"] = None if default_language is CLEAR else default_language
        if not values:
            raise ValueError("nothing to change")
        return self._compare_and_set(public_id, expected_version, values,
                                     require=ProjectStatus.ACTIVE, verb="edited")

    def archive(self, public_id: str, *, expected_version: int) -> ProjectView:
        """Retire a project. Nothing is deleted; jobs, usage and files keep their attribution."""
        return self._compare_and_set(
            public_id, expected_version, {"status": ProjectStatus.ARCHIVED.value, "archived_at": self.clock()},
            require=ProjectStatus.ACTIVE, verb="archived")

    def unarchive(self, public_id: str, *, expected_version: int) -> ProjectView:
        return self._compare_and_set(
            public_id, expected_version, {"status": ProjectStatus.ACTIVE.value, "archived_at": None},
            require=ProjectStatus.ARCHIVED, verb="unarchived")

    def _compare_and_set(self, public_id: str, expected_version: int, values: dict[str, object], *,
                         require: ProjectStatus, verb: str) -> ProjectView:
        with self.database.write() as session:
            row = _by_public_id(session, public_id)
            project_id = row.id
            if row.version != expected_version:
                raise ProjectConflictError(
                    f"project changed since it was read (version {row.version}, expected {expected_version})")
            if row.status != require.value:
                raise ProjectConflictError(f"a project that is {row.status} cannot be {verb}")
            result = session.execute(
                update(Project)
                .where(Project.id == project_id, Project.version == expected_version,
                       Project.status == require.value)
                .values(**values, version=Project.version + 1, updated_at=self.clock())
                .execution_options(synchronize_session=False)
            )
            if result.rowcount != 1:  # pragma: no cover - BEGIN IMMEDIATE makes this unreachable
                raise ProjectConflictError("project changed concurrently")
            session.expire(row)
            return _view(session.get(Project, project_id))  # type: ignore[arg-type]


__all__ = [
    "CLEAR", "ProjectConflictError", "ProjectDetail", "ProjectFormat", "ProjectNotFoundError", "ProjectOrigin",
    "PUBLIC_ID_NAMESPACE", "ProjectPage", "ProjectService", "ProjectStatus", "ProjectView", "new_project_id",
    "public_id_for", "public_ids_for_internal_ids",
]
