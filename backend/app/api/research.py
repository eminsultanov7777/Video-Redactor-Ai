"""Research source endpoints (M3.0-B): admission, immutable snapshots and integrity checks.

Routes validate strict, bounded bodies and call :class:`SourceService`. Every identifier in a path, body or
response is a public UUID. Nothing here fetches a URL, calls an AI provider or enqueues a job. Captured content
is returned only as a JSON string, never as a document with an HTML media type, so it cannot be rendered by
the browser. Validation errors on these routes omit submitted values, so content is never echoed back.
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

from app.db.models import SNAPSHOT_MAX_BYTES, from_utc_text, to_utc_text
from app.research.sources import (
    ResearchConflictError, ResearchNotFoundError, SnapshotContent, SnapshotInput, SnapshotIntegrityError,
    SnapshotView, SourceDetail, SourceInput, SourceService, SourceStatus, SourceValidationError, SourceView,
)

router = APIRouter(prefix="/api/v1", tags=["research"])

CURSOR_SEPARATOR = "~"
ProjectIdPath = Annotated[uuid.UUID, Path(description="Public project ID (UUID)")]
SourceIdPath = Annotated[uuid.UUID, Path(description="Public source ID (UUID)")]
SnapshotIdPath = Annotated[uuid.UUID, Path(description="Public snapshot ID (UUID)")]
IdempotencyKey = Annotated[str, Field(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$",
                                      description="Optional; a retry with the same key and body returns the original")]
SourceCategory = Literal["official", "licensed", "user_provided", "secondary", "unknown"]
ContentType = Literal["text/plain", "text/markdown", "text/html", "application/json"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class SnapshotIn(_Strict):
    #: The captured text. Stored as its exact UTF-8 bytes; SHA-256 and size are computed by the backend.
    content: str = Field(min_length=1, max_length=SNAPSHOT_MAX_BYTES)
    content_type: ContentType
    retrieved_at: datetime | None = Field(default=None, description="When you obtained the content (with timezone)")
    capture_note: str | None = Field(default=None, max_length=1000)


class SourceAdmitIn(_Strict):
    title: str = Field(min_length=1, max_length=300)
    source_category: SourceCategory
    url: str | None = Field(default=None, max_length=2048, description="Provenance only; never fetched")
    publisher: str | None = Field(default=None, max_length=300)
    author: str | None = Field(default=None, max_length=300)
    published_on: str | None = Field(default=None, max_length=10, description="YYYY-MM-DD when known")
    snapshot: SnapshotIn
    idempotency_key: IdempotencyKey | None = None


class SnapshotCaptureIn(SnapshotIn):
    idempotency_key: IdempotencyKey | None = None


class SourceVersionIn(_Strict):
    expected_version: int = Field(ge=1)


class SnapshotOut(_Strict):
    id: str = Field(description="Public snapshot UUID")
    source_id: str = Field(description="Public source UUID")
    version: int
    captured_at: datetime
    capture_method: Literal["manual"]
    content_type: ContentType
    size_bytes: int
    sha256: str = Field(description="SHA-256 of the stored UTF-8 bytes, computed by the backend")
    retrieved_at: datetime | None
    capture_note: str | None


class SourceOut(_Strict):
    id: str = Field(description="Public source UUID")
    project_id: str = Field(description="Public project UUID")
    title: str
    url: str | None
    source_category: SourceCategory
    publisher: str | None
    author: str | None
    published_on: str | None
    status: Literal["active", "archived"]
    version: int
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None


class SourceDetailOut(SourceOut):
    snapshot_count: int
    latest_snapshot: SnapshotOut | None


class AdmissionOut(_Strict):
    source: SourceDetailOut
    snapshot: SnapshotOut


class SourceListOut(_Strict):
    sources: list[SourceOut]
    next_cursor: str | None


class SnapshotListOut(_Strict):
    snapshots: list[SnapshotOut]
    #: Pass as ``after_version`` for the next page; ``null`` on the last page.
    next_after_version: int | None


class IntegrityOut(_Strict):
    snapshot_id: str
    status: Literal["verified", "mismatch"]
    recorded_sha256: str
    computed_sha256: str
    recorded_size_bytes: int
    computed_size_bytes: int


class SnapshotContentOut(_Strict):
    snapshot: SnapshotOut
    #: The verified captured text, exactly as submitted. Treat it as untrusted data; never render it as HTML.
    content: str


def _service(request: Request) -> SourceService:
    return SourceService(request.app.state.database)


def _call(function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except ResearchNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from None
    except SnapshotIntegrityError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    except ResearchConflictError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    except (SourceValidationError, ValueError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None


def _snapshot_out(view: SnapshotView) -> SnapshotOut:
    return SnapshotOut(**vars(view))


def _source_out(view: SourceView) -> SourceOut:
    return SourceOut(**{name: getattr(view, name) for name in SourceOut.model_fields})


def _detail_out(view: SourceDetail) -> SourceDetailOut:
    fields = {name: getattr(view, name) for name in SourceOut.model_fields}
    latest = _snapshot_out(view.latest_snapshot) if view.latest_snapshot else None
    return SourceDetailOut(**fields, snapshot_count=view.snapshot_count, latest_snapshot=latest)


def _snapshot_input(body: SnapshotIn) -> SnapshotInput:
    return SnapshotInput(content=body.content, content_type=body.content_type, retrieved_at=body.retrieved_at,
                         capture_note=body.capture_note)


def _decode_cursor(value: str) -> tuple[datetime, str]:
    created, separator, public_id = value.partition(CURSOR_SEPARATOR)
    try:
        if not separator or str(uuid.UUID(public_id)) != public_id:
            raise ValueError
        return from_utc_text(created), public_id
    except ValueError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid cursor") from None


@router.post("/projects/{project_id}/sources", response_model=AdmissionOut, status_code=status.HTTP_201_CREATED,
             responses={200: {"model": AdmissionOut, "description": "Idempotent replay of an earlier admission"}})
def admit_source(request: Request, response: Response, project_id: ProjectIdPath, body: SourceAdmitIn) -> AdmissionOut:
    """Admit a source with its first snapshot, atomically. Nothing is fetched: the content is what you submit."""
    source = SourceInput(title=body.title, source_category=body.source_category, url=body.url,
                         publisher=body.publisher, author=body.author, published_on=body.published_on)
    result = _call(_service(request).admit, str(project_id), source, _snapshot_input(body.snapshot),
                   idempotency_key=body.idempotency_key)
    if not result.created:
        response.status_code = status.HTTP_200_OK
    return AdmissionOut(source=_detail_out(result.source), snapshot=_snapshot_out(result.snapshot))


@router.get("/projects/{project_id}/sources", response_model=SourceListOut)
def list_sources(
    request: Request,
    project_id: ProjectIdPath,
    source_status: Literal["active", "archived"] | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None, max_length=80),
) -> SourceListOut:
    page = _call(_service(request).list_sources, str(project_id),
                 status=SourceStatus(source_status) if source_status else None, limit=limit,
                 after=_decode_cursor(cursor) if cursor else None)
    next_cursor = None
    if page.next_after is not None:
        next_cursor = f"{to_utc_text(page.next_after[0])}{CURSOR_SEPARATOR}{page.next_after[1]}"
    return SourceListOut(sources=[_source_out(view) for view in page.sources], next_cursor=next_cursor)


@router.get("/sources/{source_id}", response_model=SourceDetailOut)
def get_source(request: Request, source_id: SourceIdPath) -> SourceDetailOut:
    return _detail_out(_call(_service(request).get_source, str(source_id)))


@router.post("/sources/{source_id}/archive", response_model=SourceDetailOut)
def archive_source(request: Request, source_id: SourceIdPath, body: SourceVersionIn) -> SourceDetailOut:
    """Block new captures. Nothing is deleted; snapshots stay readable and verifiable."""
    return _detail_out(_call(_service(request).archive, str(source_id), expected_version=body.expected_version))


@router.post("/sources/{source_id}/unarchive", response_model=SourceDetailOut)
def unarchive_source(request: Request, source_id: SourceIdPath, body: SourceVersionIn) -> SourceDetailOut:
    return _detail_out(_call(_service(request).unarchive, str(source_id), expected_version=body.expected_version))


@router.post("/sources/{source_id}/snapshots", response_model=SnapshotOut, status_code=status.HTTP_201_CREATED,
             responses={200: {"model": SnapshotOut, "description": "Idempotent replay of an earlier capture"}})
def capture_snapshot(request: Request, response: Response, source_id: SourceIdPath,
                     body: SnapshotCaptureIn) -> SnapshotOut:
    """Append a new immutable snapshot version. Earlier snapshots are never changed."""
    result = _call(_service(request).capture, str(source_id), _snapshot_input(body),
                   idempotency_key=body.idempotency_key)
    if not result.created:
        response.status_code = status.HTTP_200_OK
    return _snapshot_out(result.snapshot)


@router.get("/sources/{source_id}/snapshots", response_model=SnapshotListOut)
def list_snapshots(
    request: Request,
    source_id: SourceIdPath,
    limit: int = Query(default=50, ge=1, le=200),
    after_version: int | None = Query(default=None, ge=0),
) -> SnapshotListOut:
    page = _call(_service(request).list_snapshots, str(source_id), limit=limit, after_version=after_version)
    return SnapshotListOut(snapshots=[_snapshot_out(view) for view in page.snapshots],
                           next_after_version=page.next_after_version)


@router.get("/snapshots/{snapshot_id}", response_model=SnapshotOut)
def get_snapshot(request: Request, snapshot_id: SnapshotIdPath) -> SnapshotOut:
    return _snapshot_out(_call(_service(request).get_snapshot, str(snapshot_id)))


@router.get("/snapshots/{snapshot_id}/integrity", response_model=IntegrityOut)
def snapshot_integrity(request: Request, snapshot_id: SnapshotIdPath) -> IntegrityOut:
    """Recompute SHA-256 and size from the stored bytes. A mismatch is reported, never repaired."""
    return IntegrityOut(**vars(_call(_service(request).verify, str(snapshot_id))))


@router.get("/snapshots/{snapshot_id}/content", response_model=SnapshotContentOut)
def snapshot_content(request: Request, snapshot_id: SnapshotIdPath) -> SnapshotContentOut:
    """The verified captured text as a JSON string; ``409`` if the integrity check fails."""
    result: SnapshotContent = _call(_service(request).content, str(snapshot_id))
    return SnapshotContentOut(snapshot=_snapshot_out(result.snapshot), content=result.content)


def _is_research_path(path: str) -> bool:
    return (path.startswith(("/api/v1/sources", "/api/v1/snapshots"))
            or (path.startswith("/api/v1/projects/") and "/sources" in path))


def install_validation_handler(app: FastAPI) -> None:
    """Validation errors on research routes omit submitted values (``input``/``ctx``), so content is never echoed.

    Other paths keep whatever handler was installed before (for example the AI routes' handler).
    """
    previous = app.exception_handlers.get(RequestValidationError)

    async def handler(request: Request, exc: RequestValidationError):
        if _is_research_path(request.url.path):
            errors = [{key: error[key] for key in ("type", "loc", "msg") if key in error} for error in exc.errors()]
            return JSONResponse(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                                content=jsonable_encoder({"detail": errors}))
        if previous is not None:
            return await previous(request, exc)
        from fastapi.exception_handlers import request_validation_exception_handler
        return await request_validation_exception_handler(request, exc)

    app.add_exception_handler(RequestValidationError, handler)


__all__ = ["install_validation_handler", "router"]
