"""Research endpoints (M3.0-B): sources and snapshots, research packages with claims and evidence, content
plans, and version/hash-bound approvals. Contract: ``docs/roadmap/M3_0_B_API_CONTRACT.md``.

Routes validate strict, bounded bodies and call the research services. Every identifier is a public UUID. Nothing
here fetches a URL, calls an AI provider or enqueues a job. Captured content is returned only inside JSON (text, or
base64 for files), never as an HTML or PDF document, so the browser cannot render it. Validation errors on these
routes omit submitted values.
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

from app.db.models import SNAPSHOT_FILE_MAX_BYTES, SNAPSHOT_TEXT_MAX_BYTES, from_utc_text, to_utc_text
from app.research.common import (
    ResearchConflictError, ResearchNotFoundError, ResearchValidationError, SnapshotIntegrityError,
)
from app.research.packages import ClaimInput, EvidenceInput, PackageService
from app.research.plans import PlanService
from app.research.sources import SnapshotInput, SourceInput, SourceService

router = APIRouter(prefix="/api/v1", tags=["research"])

SEPARATOR = "~"
_Id = Annotated[uuid.UUID, Path(description="Public UUID")]
IdempotencyKey = Annotated[str, Field(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")]
Sha256 = Annotated[str, Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")]
SourceKind = Literal["url", "text", "file"]
SourceCategory = Literal["official", "licensed", "user_provided", "secondary", "unknown"]
RightsStatus = Literal["unknown", "public_reference", "licensed", "user_owned", "restricted"]
ContentType = Literal["text/plain", "text/markdown", "text/html", "application/json", "application/pdf",
                      "image/png", "image/jpeg"]
Criticality = Literal["low", "medium", "high", "critical"]
Disposition = Literal["unresolved", "supported", "contradicted", "opinion"]
Relation = Literal["supports", "contradicts", "context"]
#: Raw locators (checked against the raw snapshot) and extract_quote (checked against a verified extraction).
LocatorType = Literal["text_quote", "char_range", "page", "section", "extract_quote"]
StoredLocatorType = LocatorType
ReviewState = Literal["draft", "approved", "rejected", "stale"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


# --------------------------------------------------------------------------- schemas: sources

class SnapshotIn(_Strict):
    content_type: ContentType
    text: str | None = Field(default=None, max_length=SNAPSHOT_TEXT_MAX_BYTES)
    content_base64: str | None = Field(default=None, max_length=(SNAPSHOT_FILE_MAX_BYTES * 4) // 3 + 8)
    original_filename: str | None = Field(default=None, max_length=255)
    retrieved_at: datetime | None = None
    capture_note: str | None = Field(default=None, max_length=1000)


class SnapshotCaptureIn(SnapshotIn):
    idempotency_key: IdempotencyKey | None = None


class SourceAdmitIn(_Strict):
    kind: SourceKind
    title: str = Field(min_length=1, max_length=300)
    url: str | None = Field(default=None, max_length=2048, description="Provenance only; never fetched")
    source_category: SourceCategory
    rights_status: RightsStatus
    terms_note: str | None = Field(default=None, max_length=1000)
    publisher: str | None = Field(default=None, max_length=300)
    author: str | None = Field(default=None, max_length=300)
    published_on: str | None = Field(default=None, max_length=10)
    snapshot: SnapshotIn
    idempotency_key: IdempotencyKey | None = None


class VersionIn(_Strict):
    expected_version: int = Field(ge=1)


class SnapshotOut(_Strict):
    id: str
    source_id: str
    version: int
    captured_at: datetime
    capture_method: Literal["manual_text", "manual_file"]
    content_type: ContentType
    size_bytes: int
    sha256: str
    original_filename: str | None
    retrieved_at: datetime | None
    capture_note: str | None
    is_latest: bool


class SourceOut(_Strict):
    id: str
    project_id: str
    kind: SourceKind
    title: str
    url: str | None
    source_category: SourceCategory
    rights_status: RightsStatus
    terms_note: str | None
    publisher: str | None
    author: str | None
    published_on: str | None
    origin_policy: Literal["manual"]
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
    next_after_version: int | None


class IntegrityOut(_Strict):
    snapshot_id: str
    status: Literal["verified", "mismatch", "missing"]
    recorded_sha256: str
    computed_sha256: str | None
    recorded_size_bytes: int
    computed_size_bytes: int | None


class SnapshotContentOut(_Strict):
    snapshot: SnapshotOut
    encoding: Literal["utf-8", "base64"]
    #: Untrusted captured content. Show text as plain text; never render it as HTML.
    content: str


# --------------------------------------------------------------------------- schemas: packages

class EvidenceIn(_Strict):
    snapshot_id: uuid.UUID
    relation: Relation
    locator_type: LocatorType
    locator: str = Field(min_length=1, max_length=2000)
    #: Required for ``extract_quote`` (the extraction of ``snapshot_id`` the quote occurs in); refused otherwise.
    extraction_id: uuid.UUID | None = None


class ClaimIn(_Strict):
    statement: str = Field(min_length=1, max_length=1000)
    criticality: Criticality
    disposition: Disposition
    evidence: list[EvidenceIn] = Field(default_factory=list, max_length=20)


class PackageIn(_Strict):
    title: str = Field(min_length=1, max_length=300)


class PackageVersionIn(_Strict):
    topic: str = Field(min_length=1, max_length=500)
    summary: str | None = Field(default=None, max_length=20000)
    claims: list[ClaimIn] = Field(default_factory=list, max_length=200)


class DecisionIn(_Strict):
    expected_sha256: Sha256
    note: str | None = Field(default=None, max_length=1000)


class ReviewOut(_Strict):
    state: ReviewState
    is_latest: bool
    decided_at: datetime | None
    stale_reasons: list[str]


class ApprovalOut(_Strict):
    id: str
    decision: Literal["approved", "rejected"]
    target_sha256: str
    reviewer: Literal["local_user"]
    note: str | None
    decided_at: datetime


class EvidenceOut(_Strict):
    id: str
    snapshot_id: str
    source_id: str
    snapshot_sha256: str
    relation: Relation
    locator_type: StoredLocatorType
    locator: str
    excerpt_sha256: str | None
    snapshot_is_latest: bool
    locator_verified: bool = Field(description=(
        "True when the locator was checked against the cited content (text_quote, char_range, extract_quote). "
        "False for page and section: a page number is not checked against the PDF's page count, and a section "
        "name has no checkable anchor. Treat unverified locators as the reviewer's citation only."))
    extraction_id: str | None
    extraction_sha256: str | None


class ClaimOut(_Strict):
    id: str
    ordinal: int
    statement: str
    criticality: Criticality
    disposition: Disposition
    evidence: list[EvidenceOut]
    package_version_id: str
    package_id: str


class PackageVersionSummaryOut(_Strict):
    id: str
    package_id: str
    version: int
    topic: str
    content_sha256: str
    claim_count: int
    unresolved_critical_count: int
    created_at: datetime
    review: ReviewOut


class PackageVersionOut(PackageVersionSummaryOut):
    summary: str | None
    claims: list[ClaimOut]
    approvals: list[ApprovalOut]


class PackageOut(_Strict):
    id: str
    project_id: str
    title: str
    created_at: datetime
    version_count: int
    latest_version_id: str | None


class PackageDetailOut(PackageOut):
    latest_version: PackageVersionSummaryOut | None


class PackageListOut(_Strict):
    packages: list[PackageOut]
    next_cursor: str | None


class PackageVersionListOut(_Strict):
    versions: list[PackageVersionSummaryOut]
    next_cursor: str | None


# --------------------------------------------------------------------------- schemas: plans

class PlanIn(_Strict):
    title: str = Field(min_length=1, max_length=300)


class PlanVersionIn(_Strict):
    research_package_version_id: uuid.UUID
    format: Literal["short", "long_form"]
    angle: str = Field(min_length=1, max_length=500)
    hook: str | None = Field(default=None, max_length=500)
    audience_promise: str | None = Field(default=None, max_length=500)
    outline: str = Field(min_length=1, max_length=20000)


class PlanVersionOut(_Strict):
    id: str
    plan_id: str
    version: int
    research_package_version_id: str
    format: Literal["short", "long_form"]
    angle: str
    hook: str | None
    audience_promise: str | None
    outline: str
    content_sha256: str
    created_at: datetime
    review: ReviewOut
    approvals: list[ApprovalOut]


class PlanOut(_Strict):
    id: str
    project_id: str
    title: str
    created_at: datetime
    version_count: int
    latest_version_id: str | None


class PlanDetailOut(PlanOut):
    latest_version: PlanVersionOut | None


class PlanListOut(_Strict):
    plans: list[PlanOut]
    next_cursor: str | None


class PlanVersionListOut(_Strict):
    versions: list[PlanVersionOut]
    next_cursor: str | None


# --------------------------------------------------------------------------- helpers

def _sources(request: Request) -> SourceService:
    return SourceService(request.app.state.database, request.app.state.layout)


def _packages(request: Request) -> PackageService:
    return PackageService(request.app.state.database, request.app.state.layout)


def _plans(request: Request) -> PlanService:
    return PlanService(request.app.state.database, request.app.state.layout)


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


def _decode_time_cursor(value: str | None) -> tuple[datetime, str] | None:
    if value is None:
        return None
    created, separator, public_id = value.partition(SEPARATOR)
    try:
        if not separator or str(uuid.UUID(public_id)) != public_id:
            raise ValueError
        return from_utc_text(created), public_id
    except ValueError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid cursor") from None


def _encode_time_cursor(after: tuple[datetime, str] | None) -> str | None:
    return None if after is None else f"{to_utc_text(after[0])}{SEPARATOR}{after[1]}"


def _decode_version_cursor(value: str | None) -> int | None:
    if value is None:
        return None
    if not value.isdigit() or not 1 <= int(value) <= 1_000_000_000:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid cursor")
    return int(value)


def _snapshot_input(body: SnapshotIn) -> SnapshotInput:
    return SnapshotInput(content_type=body.content_type, text=body.text, content_base64=body.content_base64,
                         original_filename=body.original_filename, retrieved_at=body.retrieved_at,
                         capture_note=body.capture_note)


Limit = Annotated[int, Query(ge=1, le=200)]
Cursor = Annotated[str | None, Query(max_length=80)]


# --------------------------------------------------------------------------- sources

@router.post("/projects/{project_id}/sources", response_model=AdmissionOut, status_code=status.HTTP_201_CREATED,
             responses={200: {"model": AdmissionOut, "description": "Idempotent replay"}})
def admit_source(request: Request, response: Response, project_id: _Id, body: SourceAdmitIn):
    """Admit a source with its first snapshot, atomically. Nothing is fetched."""
    source = SourceInput(kind=body.kind, title=body.title, source_category=body.source_category,
                         rights_status=body.rights_status, url=body.url, terms_note=body.terms_note,
                         publisher=body.publisher, author=body.author, published_on=body.published_on)
    result = _call(_sources(request).admit, str(project_id), source, _snapshot_input(body.snapshot),
                   idempotency_key=body.idempotency_key)
    if not result.created:
        response.status_code = status.HTTP_200_OK
    return AdmissionOut(source=_out(SourceDetailOut, result.source), snapshot=_out(SnapshotOut, result.snapshot))


@router.get("/projects/{project_id}/sources", response_model=SourceListOut)
def list_sources(request: Request, project_id: _Id,
                 source_status: Literal["active", "archived"] | None = Query(default=None, alias="status"),
                 limit: Limit = 50, cursor: Cursor = None):
    page = _call(_sources(request).list_sources, str(project_id), status=source_status, limit=limit,
                 after=_decode_time_cursor(cursor))
    return SourceListOut(sources=[_out(SourceOut, view) for view in page.sources],
                         next_cursor=_encode_time_cursor(page.next_after))


@router.get("/sources/{source_id}", response_model=SourceDetailOut)
def get_source(request: Request, source_id: _Id):
    return _out(SourceDetailOut, _call(_sources(request).get_source, str(source_id)))


@router.post("/sources/{source_id}/archive", response_model=SourceDetailOut)
def archive_source(request: Request, source_id: _Id, body: VersionIn):
    return _out(SourceDetailOut, _call(_sources(request).archive, str(source_id), expected_version=body.expected_version))


@router.post("/sources/{source_id}/unarchive", response_model=SourceDetailOut)
def unarchive_source(request: Request, source_id: _Id, body: VersionIn):
    return _out(SourceDetailOut,
                _call(_sources(request).unarchive, str(source_id), expected_version=body.expected_version))


@router.post("/sources/{source_id}/snapshots", response_model=SnapshotOut, status_code=status.HTTP_201_CREATED,
             responses={200: {"model": SnapshotOut, "description": "Idempotent replay"}})
def capture_snapshot(request: Request, response: Response, source_id: _Id, body: SnapshotCaptureIn):
    result = _call(_sources(request).capture, str(source_id), _snapshot_input(body),
                   idempotency_key=body.idempotency_key)
    if not result.created:
        response.status_code = status.HTTP_200_OK
    return _out(SnapshotOut, result.snapshot)


@router.get("/sources/{source_id}/snapshots", response_model=SnapshotListOut)
def list_snapshots(request: Request, source_id: _Id, limit: Limit = 50,
                   after_version: int | None = Query(default=None, ge=0)):
    page = _call(_sources(request).list_snapshots, str(source_id), limit=limit, after_version=after_version)
    return SnapshotListOut(snapshots=[_out(SnapshotOut, view) for view in page.snapshots],
                           next_after_version=page.next_after_version)


@router.get("/snapshots/{snapshot_id}", response_model=SnapshotOut)
def get_snapshot(request: Request, snapshot_id: _Id):
    return _out(SnapshotOut, _call(_sources(request).get_snapshot, str(snapshot_id)))


@router.get("/snapshots/{snapshot_id}/integrity", response_model=IntegrityOut)
def snapshot_integrity(request: Request, snapshot_id: _Id):
    return _out(IntegrityOut, _call(_sources(request).verify, str(snapshot_id)))


@router.get("/snapshots/{snapshot_id}/content", response_model=SnapshotContentOut)
def snapshot_content(request: Request, snapshot_id: _Id):
    result = _call(_sources(request).content, str(snapshot_id))
    return SnapshotContentOut(snapshot=_out(SnapshotOut, result.snapshot), encoding=result.encoding,
                              content=result.content)


# --------------------------------------------------------------------------- research packages

@router.post("/projects/{project_id}/research-packages", response_model=PackageOut,
             status_code=status.HTTP_201_CREATED)
def create_package(request: Request, project_id: _Id, body: PackageIn):
    return _out(PackageOut, _call(_packages(request).create_package, str(project_id), title=body.title))


@router.get("/projects/{project_id}/research-packages", response_model=PackageListOut)
def list_packages(request: Request, project_id: _Id, limit: Limit = 50, cursor: Cursor = None):
    rows, after = _call(_packages(request).list_packages, str(project_id), limit=limit,
                        after=_decode_time_cursor(cursor))
    return PackageListOut(packages=[_out(PackageOut, view) for view in rows], next_cursor=_encode_time_cursor(after))


@router.get("/research-packages/{package_id}", response_model=PackageDetailOut)
def get_package(request: Request, package_id: _Id):
    return _out(PackageDetailOut, _call(_packages(request).get_package, str(package_id)))


@router.post("/research-packages/{package_id}/versions", response_model=PackageVersionOut,
             status_code=status.HTTP_201_CREATED)
def create_package_version(request: Request, package_id: _Id, body: PackageVersionIn):
    claims = [ClaimInput(statement=claim.statement, criticality=claim.criticality, disposition=claim.disposition,
                         evidence=[EvidenceInput(snapshot_id=str(item.snapshot_id), relation=item.relation,
                                                 locator_type=item.locator_type, locator=item.locator,
                                                 extraction_id=str(item.extraction_id) if item.extraction_id
                                                 else None)
                                   for item in claim.evidence])
              for claim in body.claims]
    return _out(PackageVersionOut, _call(_packages(request).create_version, str(package_id), topic=body.topic,
                                         summary=body.summary, claims=claims))


@router.get("/research-packages/{package_id}/versions", response_model=PackageVersionListOut)
def list_package_versions(request: Request, package_id: _Id, limit: Limit = 50, cursor: Cursor = None):
    rows, before = _call(_packages(request).list_versions, str(package_id), limit=limit,
                         before_version=_decode_version_cursor(cursor))
    return PackageVersionListOut(versions=[_out(PackageVersionSummaryOut, view) for view in rows],
                                 next_cursor=None if before is None else str(before))


@router.get("/research-package-versions/{version_id}", response_model=PackageVersionOut)
def get_package_version(request: Request, version_id: _Id):
    return _out(PackageVersionOut, _call(_packages(request).get_version, str(version_id)))


@router.get("/claims/{claim_id}", response_model=ClaimOut)
def get_claim(request: Request, claim_id: _Id):
    return _out(ClaimOut, _call(_packages(request).get_claim, str(claim_id)))


@router.post("/research-package-versions/{version_id}/approve", response_model=PackageVersionOut)
def approve_package_version(request: Request, version_id: _Id, body: DecisionIn):
    return _out(PackageVersionOut, _call(_packages(request).decide, str(version_id), decision="approved",
                                         expected_sha256=body.expected_sha256, note=body.note))


@router.post("/research-package-versions/{version_id}/reject", response_model=PackageVersionOut)
def reject_package_version(request: Request, version_id: _Id, body: DecisionIn):
    return _out(PackageVersionOut, _call(_packages(request).decide, str(version_id), decision="rejected",
                                         expected_sha256=body.expected_sha256, note=body.note))


# --------------------------------------------------------------------------- content plans

@router.post("/projects/{project_id}/content-plans", response_model=PlanOut, status_code=status.HTTP_201_CREATED)
def create_plan(request: Request, project_id: _Id, body: PlanIn):
    return _out(PlanOut, _call(_plans(request).create_plan, str(project_id), title=body.title))


@router.get("/projects/{project_id}/content-plans", response_model=PlanListOut)
def list_plans(request: Request, project_id: _Id, limit: Limit = 50, cursor: Cursor = None):
    rows, after = _call(_plans(request).list_plans, str(project_id), limit=limit, after=_decode_time_cursor(cursor))
    return PlanListOut(plans=[_out(PlanOut, view) for view in rows], next_cursor=_encode_time_cursor(after))


@router.get("/content-plans/{plan_id}", response_model=PlanDetailOut)
def get_plan(request: Request, plan_id: _Id):
    return _out(PlanDetailOut, _call(_plans(request).get_plan, str(plan_id)))


@router.post("/content-plans/{plan_id}/versions", response_model=PlanVersionOut, status_code=status.HTTP_201_CREATED)
def create_plan_version(request: Request, plan_id: _Id, body: PlanVersionIn):
    return _out(PlanVersionOut, _call(
        _plans(request).create_version, str(plan_id),
        research_package_version_id=str(body.research_package_version_id), format=body.format, angle=body.angle,
        hook=body.hook, audience_promise=body.audience_promise, outline=body.outline))


@router.get("/content-plans/{plan_id}/versions", response_model=PlanVersionListOut)
def list_plan_versions(request: Request, plan_id: _Id, limit: Limit = 50, cursor: Cursor = None):
    rows, before = _call(_plans(request).list_versions, str(plan_id), limit=limit,
                         before_version=_decode_version_cursor(cursor))
    return PlanVersionListOut(versions=[_out(PlanVersionOut, view) for view in rows],
                              next_cursor=None if before is None else str(before))


@router.get("/content-plan-versions/{version_id}", response_model=PlanVersionOut)
def get_plan_version(request: Request, version_id: _Id):
    return _out(PlanVersionOut, _call(_plans(request).get_version, str(version_id)))


@router.post("/content-plan-versions/{version_id}/approve", response_model=PlanVersionOut)
def approve_plan_version(request: Request, version_id: _Id, body: DecisionIn):
    return _out(PlanVersionOut, _call(_plans(request).decide, str(version_id), decision="approved",
                                      expected_sha256=body.expected_sha256, note=body.note))


@router.post("/content-plan-versions/{version_id}/reject", response_model=PlanVersionOut)
def reject_plan_version(request: Request, version_id: _Id, body: DecisionIn):
    return _out(PlanVersionOut, _call(_plans(request).decide, str(version_id), decision="rejected",
                                      expected_sha256=body.expected_sha256, note=body.note))


# --------------------------------------------------------------------------- validation errors

_RESEARCH_PREFIXES = ("/api/v1/sources", "/api/v1/snapshots", "/api/v1/research-packages",
                      "/api/v1/research-package-versions", "/api/v1/claims", "/api/v1/content-plans",
                      "/api/v1/content-plan-versions")
_PROJECT_CHILDREN = ("/sources", "/research-packages", "/content-plans")


def is_research_path(path: str) -> bool:
    if path.startswith(_RESEARCH_PREFIXES):
        return True
    return path.startswith("/api/v1/projects/") and any(child in path for child in _PROJECT_CHILDREN)


def install_validation_handler(app: FastAPI) -> None:
    """Validation errors on research routes omit submitted values; other paths keep the earlier handler."""
    previous = app.exception_handlers.get(RequestValidationError)

    async def handler(request: Request, exc: RequestValidationError):
        if is_research_path(request.url.path):
            errors = [{key: error[key] for key in ("type", "loc", "msg") if key in error} for error in exc.errors()]
            return JSONResponse(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                                content=jsonable_encoder({"detail": errors}))
        if previous is not None:
            return await previous(request, exc)
        from fastapi.exception_handlers import request_validation_exception_handler
        return await request_validation_exception_handler(request, exc)

    app.add_exception_handler(RequestValidationError, handler)


__all__ = ["install_validation_handler", "is_research_path", "router"]
