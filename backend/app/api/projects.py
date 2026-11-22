"""Project endpoints (M3.0-A): create, list, detail, edit, archive and unarchive.

Routes only validate strict, bounded bodies and call :class:`ProjectService`.
There is no delete route: archive is the only way to retire a project. Nothing
here enqueues work or calls an AI provider.

The resource ``id`` is the project's **public ID**, a canonical UUID used in every
path and pagination cursor. It is not the internal database key that
``jobs.project_id`` and ``ai_usage.project_id`` reference (legacy internal keys can
be arbitrary text and are never accepted in a path or cursor).
"""

from __future__ import annotations

import unicodedata
import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.db.models import from_utc_text, to_utc_text
from app.projects.service import (
    CLEAR, ProjectConflictError, ProjectFormat, ProjectNotFoundError, ProjectService, ProjectStatus, ProjectView,
)

router = APIRouter(prefix="/api/v1/projects", tags=["projects"])

MAX_NAME_LENGTH = 200
#: The public project ID; anything that is not a UUID is rejected with 422 before reaching the service.
ProjectIdPath = Annotated[uuid.UUID, Path(description="Public project ID (UUID), not the internal database key")]
LanguageTag = Annotated[str, Field(min_length=2, max_length=35, pattern=r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$")]
CURSOR_SEPARATOR = "~"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _clean_name(value: str) -> str:
    value = value.strip()
    if not 1 <= len(value) <= MAX_NAME_LENGTH:
        raise ValueError(f"the name must be 1 to {MAX_NAME_LENGTH} characters")
    if any(unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp") for ch in value):
        raise ValueError("the name must not contain control or formatting characters")
    return value


class ProjectCreateIn(_Strict):
    name: str = Field(max_length=MAX_NAME_LENGTH + 64)
    default_format: Literal["short", "long_form"] | None = None
    default_language: LanguageTag | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        return _clean_name(value)


class ProjectUpdateIn(_Strict):
    """Send only the fields to change; ``null`` clears an optional default. ``expected_version`` is required."""

    expected_version: int = Field(ge=1)
    name: str | None = Field(default=None, max_length=MAX_NAME_LENGTH + 64)
    default_format: Literal["short", "long_form"] | None = None
    default_language: LanguageTag | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, value: str | None) -> str | None:
        if value is None:
            raise ValueError("the name cannot be cleared")
        return _clean_name(value)


class ProjectVersionIn(_Strict):
    expected_version: int = Field(ge=1)


class ProjectOut(_Strict):
    #: Public project ID (canonical UUID). Use it in paths and cursors. It is not the internal key that
    #: ``project_id`` on jobs and AI usage records refers to.
    id: str = Field(description="Public project ID (UUID); not the internal key referenced by jobs or AI usage")
    name: str
    status: Literal["active", "archived"]
    #: ``legacy_unresolved``: a placeholder created by migration for an ID that existed before projects.
    origin: Literal["user", "legacy_unresolved"]
    default_format: Literal["short", "long_form"] | None
    default_language: str | None
    version: int
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None
    #: True unless the project was explicitly opted in to cloud AI processing. Not editable through PATCH; only
    #: ``POST /projects/{id}/cloud-processing/enable`` and ``/disable`` change it.
    confidential: bool
    cloud_opt_in_version: str | None
    cloud_opt_in_at: datetime | None


class ProjectDetailOut(ProjectOut):
    job_count: int
    ai_usage_count: int


class ProjectListOut(_Strict):
    projects: list[ProjectOut]
    #: Pass as ``cursor`` to get the next (older) page; ``null`` on the last page.
    next_cursor: str | None


def _service(request: Request) -> ProjectService:
    return ProjectService(request.app.state.database)


def _out(view: ProjectView) -> ProjectOut:
    return ProjectOut(**{name: getattr(view, name) for name in ProjectOut.model_fields})


def _call(function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except ProjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "project not found") from None
    except ProjectConflictError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None


def _decode_cursor(value: str) -> tuple[datetime, str]:
    created, separator, public_id = value.partition(CURSOR_SEPARATOR)
    try:
        if not separator or str(uuid.UUID(public_id)) != public_id:
            raise ValueError
        return from_utc_text(created), public_id
    except ValueError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid cursor") from None


@router.post("", response_model=ProjectOut, status_code=status.HTTP_201_CREATED)
def create_project(request: Request, body: ProjectCreateIn) -> ProjectOut:
    return _out(_call(_service(request).create, name=body.name,
                      default_format=ProjectFormat(body.default_format) if body.default_format else None,
                      default_language=body.default_language))


@router.get("", response_model=ProjectListOut)
def list_projects(
    request: Request,
    project_status: Literal["active", "archived"] | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None, max_length=80),
) -> ProjectListOut:
    page = _call(_service(request).list, status=ProjectStatus(project_status) if project_status else None,
                 limit=limit, after=_decode_cursor(cursor) if cursor else None)
    next_cursor = None
    if page.next_after is not None:
        next_cursor = f"{to_utc_text(page.next_after[0])}{CURSOR_SEPARATOR}{page.next_after[1]}"
    return ProjectListOut(projects=[_out(view) for view in page.projects], next_cursor=next_cursor)


@router.get("/{project_id}", response_model=ProjectDetailOut)
def get_project(request: Request, project_id: ProjectIdPath) -> ProjectDetailOut:
    detail = _call(_service(request).get, str(project_id))
    return ProjectDetailOut(**{name: getattr(detail, name) for name in ProjectDetailOut.model_fields})


@router.patch("/{project_id}", response_model=ProjectOut)
def update_project(request: Request, project_id: ProjectIdPath, body: ProjectUpdateIn) -> ProjectOut:
    """Rename or change defaults. ``409`` if the version is stale or the project is archived."""
    sent = body.model_fields_set
    default_format = None
    if "default_format" in sent:
        default_format = ProjectFormat(body.default_format) if body.default_format else CLEAR
    default_language = None
    if "default_language" in sent:
        default_language = body.default_language if body.default_language else CLEAR
    return _out(_call(_service(request).update, str(project_id), expected_version=body.expected_version,
                      name=body.name if "name" in sent else None,
                      default_format=default_format, default_language=default_language))


@router.post("/{project_id}/archive", response_model=ProjectOut)
def archive_project(request: Request, project_id: ProjectIdPath, body: ProjectVersionIn) -> ProjectOut:
    """Archive is explicit and reversible; it deletes nothing."""
    return _out(_call(_service(request).archive, str(project_id), expected_version=body.expected_version))


@router.post("/{project_id}/unarchive", response_model=ProjectOut)
def unarchive_project(request: Request, project_id: ProjectIdPath, body: ProjectVersionIn) -> ProjectOut:
    return _out(_call(_service(request).unarchive, str(project_id), expected_version=body.expected_version))


__all__ = ["router"]
