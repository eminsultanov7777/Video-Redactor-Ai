"""Source admission and immutable snapshots (M3.0-B).

* Admission is manual. The caller supplies the captured content with its provenance, and nothing is fetched. A
  source and its first snapshot are created in one ``BEGIN IMMEDIATE`` transaction, so a failed admission
  leaves no rows.
* A snapshot stores the exact UTF-8 bytes of the submitted text. ``sha256`` and ``size_bytes`` are computed
  here from those bytes and are never accepted from the caller.
* Snapshots are never updated or deleted, and sources are never deleted. Database triggers (migration 0007)
  enforce this too, and this module has no code path that tries.
* Callers address everything by public UUID. Internal keys never leave this module.
* An optional idempotency key makes a retry return the original resource. Reusing a key for a different
  request is a conflict.

See ``docs/roadmap/M3_0_B_SOURCE_ADMISSION_SPEC.md``.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from enum import Enum
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import and_, func, or_, select, update

from app.db.engine import Database
from app.db.models import (
    SNAPSHOT_CONTENT_TYPES, SNAPSHOT_MAX_BYTES, SOURCE_CATEGORIES, Project, Source, SourceSnapshot, utc_now,
)
from app.runtime.logging_setup import SecretRedactor

MAX_TEXT_FIELD = 300
MAX_NOTE = 1000
MAX_URL = 2048
#: A user-supplied retrieval time may run slightly ahead of this clock, but no further.
RETRIEVED_AT_FUTURE_TOLERANCE = timedelta(minutes=5)
CAPTURE_METHOD = "manual"

_REDACTOR = SecretRedactor()


class SourceStatus(str, Enum):
    ACTIVE = "active"
    ARCHIVED = "archived"


class ResearchNotFoundError(LookupError):
    """No project, source or snapshot has this public ID."""


class ResearchConflictError(RuntimeError):
    """Not allowed in the current state (archived, stale version, idempotency-key reuse)."""


class SnapshotIntegrityError(RuntimeError):
    """The stored snapshot no longer matches its recorded SHA-256 or size; it is never served or repaired."""


class SourceValidationError(ValueError):
    """Invalid metadata or content. Messages name the field, never the submitted value."""


@dataclass(frozen=True)
class SourceInput:
    title: str
    source_category: str
    url: str | None = None
    publisher: str | None = None
    author: str | None = None
    published_on: str | None = None


@dataclass(frozen=True)
class SnapshotInput:
    content: str
    content_type: str
    retrieved_at: datetime | None = None
    capture_note: str | None = None


@dataclass(frozen=True)
class SnapshotView:
    id: str
    source_id: str
    version: int
    captured_at: datetime
    capture_method: str
    content_type: str
    size_bytes: int
    sha256: str
    retrieved_at: datetime | None
    capture_note: str | None


@dataclass(frozen=True)
class SourceView:
    id: str
    project_id: str
    title: str
    url: str | None
    source_category: str
    publisher: str | None
    author: str | None
    published_on: str | None
    status: SourceStatus
    version: int
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None


@dataclass(frozen=True)
class SourceDetail(SourceView):
    snapshot_count: int
    latest_snapshot: SnapshotView | None


@dataclass(frozen=True)
class AdmissionResult:
    source: SourceDetail
    snapshot: SnapshotView
    #: False when an idempotent replay returned the original resources.
    created: bool


@dataclass(frozen=True)
class CaptureResult:
    snapshot: SnapshotView
    created: bool


@dataclass(frozen=True)
class SourcePage:
    sources: list[SourceView]
    next_after: tuple[datetime, str] | None


@dataclass(frozen=True)
class SnapshotPage:
    snapshots: list[SnapshotView]
    next_after_version: int | None


@dataclass(frozen=True)
class IntegrityReport:
    snapshot_id: str
    status: str  # "verified" | "mismatch"
    recorded_sha256: str
    computed_sha256: str
    recorded_size_bytes: int
    computed_size_bytes: int


@dataclass(frozen=True)
class SnapshotContent:
    snapshot: SnapshotView
    content: str


# --------------------------------------------------------------------------- validation

def _clean_text(field: str, value: str | None, *, required: bool, maximum: int, multiline: bool = False) -> str | None:
    if value is None:
        if required:
            raise SourceValidationError(f"{field} is required")
        return None
    value = value.strip()
    if not value:
        if required:
            raise SourceValidationError(f"{field} is required")
        return None
    if len(value) > maximum:
        raise SourceValidationError(f"{field} must be at most {maximum} characters")
    allowed = {"\n", "\t"} if multiline else set()
    if any(unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp") and ch not in allowed for ch in value):
        raise SourceValidationError(f"{field} must not contain control or formatting characters")
    return value


def _clean_url(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    value = value.strip()
    if len(value) > MAX_URL:
        raise SourceValidationError(f"url must be at most {MAX_URL} characters")
    if any(ch.isspace() or unicodedata.category(ch) in ("Cc", "Cf") for ch in value):
        raise SourceValidationError("url must not contain whitespace or control characters")
    try:
        parts = urlsplit(value)
        port = parts.port  # raises ValueError for an invalid port
    except ValueError:
        raise SourceValidationError("url is not a valid absolute http(s) URL") from None
    del port
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise SourceValidationError("url must be an absolute http or https URL")
    if parts.username is not None or parts.password is not None:
        raise SourceValidationError("url must not contain user information (credentials are never stored)")
    if not value.startswith(("http://", "https://")):  # stored exactly as entered; the scheme must be lowercase
        raise SourceValidationError("url must start with lowercase http:// or https://")
    return value


def _clean_date(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    value = value.strip()
    try:
        if len(value) != 10:
            raise ValueError
        date.fromisoformat(value)
    except ValueError:
        raise SourceValidationError("published_on must be a calendar date (YYYY-MM-DD)") from None
    return value


def _reject_credentials(fields: dict[str, str | None]) -> None:
    for name, value in fields.items():
        if value and _REDACTOR.contains_secret(value):
            raise SourceValidationError(
                f"{name} appears to contain a credential or secret; credentials are never stored in sources")


def validate_source(source: SourceInput) -> SourceInput:
    if source.source_category not in SOURCE_CATEGORIES:
        raise SourceValidationError("source_category is not a supported category")
    clean = SourceInput(
        title=_clean_text("title", source.title, required=True, maximum=MAX_TEXT_FIELD),  # type: ignore[arg-type]
        source_category=source.source_category,
        url=_clean_url(source.url),
        publisher=_clean_text("publisher", source.publisher, required=False, maximum=MAX_TEXT_FIELD),
        author=_clean_text("author", source.author, required=False, maximum=MAX_TEXT_FIELD),
        published_on=_clean_date(source.published_on),
    )
    _reject_credentials({"title": clean.title, "url": clean.url, "publisher": clean.publisher,
                         "author": clean.author})
    return clean


def validate_snapshot(snapshot: SnapshotInput, *, now: datetime) -> tuple[SnapshotInput, bytes]:
    if snapshot.content_type not in SNAPSHOT_CONTENT_TYPES:
        raise SourceValidationError("content_type is not a supported content type")
    if not isinstance(snapshot.content, str) or snapshot.content == "":
        raise SourceValidationError("content is required")
    try:
        data = snapshot.content.encode("utf-8")  # exact representation: no newline or Unicode normalisation
    except UnicodeEncodeError:
        raise SourceValidationError("content must be valid Unicode text") from None
    if len(data) > SNAPSHOT_MAX_BYTES:
        raise SourceValidationError(f"content must be at most {SNAPSHOT_MAX_BYTES} bytes as UTF-8")
    retrieved_at = snapshot.retrieved_at
    if retrieved_at is not None:
        if retrieved_at.tzinfo is None or retrieved_at.utcoffset() is None:
            raise SourceValidationError("retrieved_at must include a timezone")
        if retrieved_at > now + RETRIEVED_AT_FUTURE_TOLERANCE:
            raise SourceValidationError("retrieved_at must not be in the future")
        retrieved_at = retrieved_at.astimezone(timezone.utc)
    note = _clean_text("capture_note", snapshot.capture_note, required=False, maximum=MAX_NOTE, multiline=True)
    _reject_credentials({"content": snapshot.content, "capture_note": note})
    return SnapshotInput(content=snapshot.content, content_type=snapshot.content_type, retrieved_at=retrieved_at,
                         capture_note=note), data


def _request_digest(parent_public_id: str, payload: dict[str, Any]) -> str:
    canonical = json.dumps({"parent": parent_public_id, **payload}, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _snapshot_payload(snapshot: SnapshotInput) -> dict[str, Any]:
    payload = asdict(snapshot)
    payload["retrieved_at"] = snapshot.retrieved_at.isoformat() if snapshot.retrieved_at else None
    return payload


# --------------------------------------------------------------------------- views

def _snapshot_view(row: SourceSnapshot, source_public_id: str) -> SnapshotView:
    return SnapshotView(
        id=row.public_id, source_id=source_public_id, version=row.version, captured_at=row.captured_at,
        capture_method=row.capture_method, content_type=row.content_type, size_bytes=row.size_bytes,
        sha256=row.sha256, retrieved_at=row.retrieved_at, capture_note=row.capture_note,
    )


def _source_view(row: Source, project_public_id: str) -> SourceView:
    return SourceView(
        id=row.public_id, project_id=project_public_id, title=row.title, url=row.url,
        source_category=row.source_category, publisher=row.publisher, author=row.author,
        published_on=row.published_on, status=SourceStatus(row.status), version=row.version,
        created_at=row.created_at, updated_at=row.updated_at, archived_at=row.archived_at,
    )


def new_public_id() -> str:
    return str(uuid.uuid4())


class SourceService:
    def __init__(self, database: Database, *, clock: Callable[[], datetime] = utc_now,
                 id_factory: Callable[[], str] = new_public_id) -> None:
        self.database = database
        self.clock = clock
        self.id_factory = id_factory

    # ------------------------------------------------------------------ helpers (inside a session)

    @staticmethod
    def _project(session, project_public_id: str) -> Project:
        row = session.scalars(select(Project).where(Project.public_id == project_public_id)).first()
        if row is None:
            raise ResearchNotFoundError("project not found")
        return row

    @staticmethod
    def _source(session, source_public_id: str) -> tuple[Source, Project]:
        found = session.execute(
            select(Source, Project).join(Project, Project.id == Source.project_id)
            .where(Source.public_id == source_public_id)
        ).first()
        if found is None:
            raise ResearchNotFoundError("source not found")
        return found[0], found[1]

    @staticmethod
    def _snapshot(session, snapshot_public_id: str) -> tuple[SourceSnapshot, Source]:
        found = session.execute(
            select(SourceSnapshot, Source).join(Source, Source.id == SourceSnapshot.source_id)
            .where(SourceSnapshot.public_id == snapshot_public_id)
        ).first()
        if found is None:
            raise ResearchNotFoundError("snapshot not found")
        return found[0], found[1]

    def _detail(self, session, source: Source, project: Project) -> SourceDetail:
        count = session.scalar(select(func.count()).select_from(SourceSnapshot)
                               .where(SourceSnapshot.source_id == source.id)) or 0
        latest = session.scalars(select(SourceSnapshot).where(SourceSnapshot.source_id == source.id)
                                 .order_by(SourceSnapshot.version.desc()).limit(1)).first()
        return SourceDetail(**vars(_source_view(source, project.public_id)), snapshot_count=count,
                            latest_snapshot=_snapshot_view(latest, source.public_id) if latest else None)

    def _insert_snapshot(self, session, source: Source, snapshot: SnapshotInput, data: bytes, *, version: int,
                         now: datetime, idempotency_key: str | None, request_sha256: str | None) -> SourceSnapshot:
        row = SourceSnapshot(
            public_id=self.id_factory(), source_id=source.id, version=version, captured_at=now,
            capture_method=CAPTURE_METHOD, content_type=snapshot.content_type, content=data,
            size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest(), retrieved_at=snapshot.retrieved_at,
            capture_note=snapshot.capture_note, idempotency_key=idempotency_key, request_sha256=request_sha256,
        )
        session.add(row)
        session.flush()
        return row

    # ------------------------------------------------------------------ admission and capture

    def admit(self, project_public_id: str, source: SourceInput, snapshot: SnapshotInput, *,
              idempotency_key: str | None = None) -> AdmissionResult:
        """Create a source and its snapshot version 1 atomically in an active project."""
        now = self.clock()
        clean_source = validate_source(source)
        clean_snapshot, data = validate_snapshot(snapshot, now=now)
        digest = None
        if idempotency_key is not None:
            digest = _request_digest(project_public_id,
                                     {"source": asdict(clean_source), "snapshot": _snapshot_payload(clean_snapshot)})
        with self.database.write() as session:
            if idempotency_key is not None:
                existing = session.scalars(
                    select(Source).where(Source.admission_idempotency_key == idempotency_key)).first()
                if existing is not None:
                    if existing.admission_request_sha256 != digest:
                        raise ResearchConflictError("this idempotency key was already used for a different admission")
                    project = session.get(Project, existing.project_id)
                    first = session.scalars(select(SourceSnapshot).where(
                        SourceSnapshot.source_id == existing.id, SourceSnapshot.version == 1)).one()
                    return AdmissionResult(self._detail(session, existing, project),
                                           _snapshot_view(first, existing.public_id), created=False)
            project = self._project(session, project_public_id)
            if project.status != "active":
                raise ResearchConflictError("sources cannot be admitted to an archived project")
            row = Source(
                public_id=self.id_factory(), project_id=project.id, title=clean_source.title,
                url=clean_source.url, source_category=clean_source.source_category,
                publisher=clean_source.publisher, author=clean_source.author,
                published_on=clean_source.published_on, status=SourceStatus.ACTIVE.value, version=1,
                created_at=now, updated_at=now, archived_at=None,
                admission_idempotency_key=idempotency_key, admission_request_sha256=digest,
            )
            session.add(row)
            session.flush()
            first = self._insert_snapshot(session, row, clean_snapshot, data, version=1, now=now,
                                          idempotency_key=None, request_sha256=None)
            return AdmissionResult(self._detail(session, row, project), _snapshot_view(first, row.public_id),
                                   created=True)

    def capture(self, source_public_id: str, snapshot: SnapshotInput, *,
                idempotency_key: str | None = None) -> CaptureResult:
        """Append the next snapshot version. Earlier snapshots are never touched."""
        now = self.clock()
        clean_snapshot, data = validate_snapshot(snapshot, now=now)
        digest = None
        if idempotency_key is not None:
            digest = _request_digest(source_public_id, {"snapshot": _snapshot_payload(clean_snapshot)})
        with self.database.write() as session:
            if idempotency_key is not None:
                found = session.execute(
                    select(SourceSnapshot, Source).join(Source, Source.id == SourceSnapshot.source_id)
                    .where(SourceSnapshot.idempotency_key == idempotency_key)).first()
                if found is not None:
                    if found[0].request_sha256 != digest:
                        raise ResearchConflictError("this idempotency key was already used for a different capture")
                    return CaptureResult(_snapshot_view(found[0], found[1].public_id), created=False)
            source, project = self._source(session, source_public_id)
            if source.status != SourceStatus.ACTIVE.value:
                raise ResearchConflictError("an archived source cannot capture new snapshots")
            if project.status != "active":
                raise ResearchConflictError("sources of an archived project cannot capture new snapshots")
            latest = session.scalar(select(func.max(SourceSnapshot.version))
                                    .where(SourceSnapshot.source_id == source.id)) or 0
            row = self._insert_snapshot(session, source, clean_snapshot, data, version=latest + 1, now=now,
                                        idempotency_key=idempotency_key, request_sha256=digest)
            return CaptureResult(_snapshot_view(row, source.public_id), created=True)

    # ------------------------------------------------------------------ reads

    def list_sources(self, project_public_id: str, *, status: SourceStatus | None = None, limit: int = 50,
                     after: tuple[datetime, str] | None = None) -> SourcePage:
        """Newest first, paged by the unique ``(created_at, public_id)`` key."""
        if not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")
        with self.database.read() as session:
            project = self._project(session, project_public_id)
            query = (select(Source).where(Source.project_id == project.id)
                     .order_by(Source.created_at.desc(), Source.public_id.desc()).limit(limit + 1))
            if status is not None:
                query = query.where(Source.status == status.value)
            if after is not None:
                created_at, public_id = after
                query = query.where(or_(Source.created_at < created_at,
                                        and_(Source.created_at == created_at, Source.public_id < public_id)))
            rows = list(session.scalars(query))
        more = len(rows) > limit
        rows = rows[:limit]
        return SourcePage([_source_view(row, project.public_id) for row in rows],
                          (rows[-1].created_at, rows[-1].public_id) if more else None)

    def get_source(self, source_public_id: str) -> SourceDetail:
        with self.database.read() as session:
            source, project = self._source(session, source_public_id)
            return self._detail(session, source, project)

    def list_snapshots(self, source_public_id: str, *, limit: int = 50,
                       after_version: int | None = None) -> SnapshotPage:
        """Snapshot metadata, oldest first; never the content."""
        if not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")
        with self.database.read() as session:
            source, _project = self._source(session, source_public_id)
            query = (select(SourceSnapshot).where(SourceSnapshot.source_id == source.id)
                     .order_by(SourceSnapshot.version).limit(limit + 1))
            if after_version is not None:
                query = query.where(SourceSnapshot.version > after_version)
            rows = list(session.scalars(query))
        more = len(rows) > limit
        rows = rows[:limit]
        return SnapshotPage([_snapshot_view(row, source.public_id) for row in rows],
                            rows[-1].version if more else None)

    def get_snapshot(self, snapshot_public_id: str) -> SnapshotView:
        with self.database.read() as session:
            snapshot, source = self._snapshot(session, snapshot_public_id)
            return _snapshot_view(snapshot, source.public_id)

    def verify(self, snapshot_public_id: str) -> IntegrityReport:
        """Recompute SHA-256 and size from the stored bytes. Reports a mismatch; never repairs anything."""
        with self.database.read() as session:
            snapshot, _source = self._snapshot(session, snapshot_public_id)
            data = snapshot.content if isinstance(snapshot.content, bytes) else bytes(snapshot.content or b"")
            computed = hashlib.sha256(data).hexdigest()
            ok = computed == snapshot.sha256 and len(data) == snapshot.size_bytes
            return IntegrityReport(snapshot.public_id, "verified" if ok else "mismatch", snapshot.sha256, computed,
                                   snapshot.size_bytes, len(data))

    def content(self, snapshot_public_id: str) -> SnapshotContent:
        """The verified captured text. Corrupted content raises instead of being served as evidence."""
        with self.database.read() as session:
            snapshot, source = self._snapshot(session, snapshot_public_id)
            data = snapshot.content if isinstance(snapshot.content, bytes) else bytes(snapshot.content or b"")
            if hashlib.sha256(data).hexdigest() != snapshot.sha256 or len(data) != snapshot.size_bytes:
                raise SnapshotIntegrityError("snapshot integrity check failed; the content is not served")
            return SnapshotContent(_snapshot_view(snapshot, source.public_id), data.decode("utf-8"))

    # ------------------------------------------------------------------ lifecycle

    def archive(self, source_public_id: str, *, expected_version: int) -> SourceDetail:
        """Block new captures. Nothing is deleted; snapshots stay readable and verifiable."""
        return self._compare_and_set(source_public_id, expected_version,
                                     {"status": SourceStatus.ARCHIVED.value, "archived_at": self.clock()},
                                     require=SourceStatus.ACTIVE, verb="archived")

    def unarchive(self, source_public_id: str, *, expected_version: int) -> SourceDetail:
        return self._compare_and_set(source_public_id, expected_version,
                                     {"status": SourceStatus.ACTIVE.value, "archived_at": None},
                                     require=SourceStatus.ARCHIVED, verb="unarchived")

    def _compare_and_set(self, source_public_id: str, expected_version: int, values: dict[str, object], *,
                         require: SourceStatus, verb: str) -> SourceDetail:
        with self.database.write() as session:
            source, project = self._source(session, source_public_id)
            if source.version != expected_version:
                raise ResearchConflictError(
                    f"source changed since it was read (version {source.version}, expected {expected_version})")
            if source.status != require.value:
                raise ResearchConflictError(f"a source that is {source.status} cannot be {verb}")
            session.execute(
                update(Source)
                .where(Source.id == source.id, Source.version == expected_version, Source.status == require.value)
                .values(**values, version=Source.version + 1, updated_at=self.clock())
                .execution_options(synchronize_session=False)
            )
            session.expire(source)
            return self._detail(session, session.get(Source, source.id), project)


__all__ = [
    "AdmissionResult", "CaptureResult", "IntegrityReport", "ResearchConflictError", "ResearchNotFoundError",
    "SnapshotContent", "SnapshotInput", "SnapshotIntegrityError", "SnapshotPage", "SnapshotView", "SourceDetail",
    "SourceInput", "SourcePage", "SourceService", "SourceStatus", "SourceValidationError", "SourceView",
    "validate_snapshot", "validate_source",
]
