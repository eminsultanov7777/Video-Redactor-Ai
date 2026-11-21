"""Source admission and immutable snapshots (M3.0-B; blueprint §7, §9, §10).

* **Manual admission only.** The caller supplies the captured text or file with its provenance. Nothing is
  fetched: a URL is provenance, and the automatic-retrieval allowlist (:data:`FEED_ALLOWLIST`) is empty in M3.0.
* **Storage.** Captured bytes go to a private file under ``DATA_ROOT`` whose path is generated from public UUIDs,
  never from user input (``projects/<project>/research/sources/<source>/snapshots/<snapshot><ext>``). The file is
  written create-only, so nothing is ever overwritten. The database holds the metadata, the relative path, and a
  SHA-256 and size computed here.
* **Atomicity.** Rows and the file are written inside one ``BEGIN IMMEDIATE`` transaction. If the transaction
  fails, the file it created is removed (it was never referenced), so a failed admission leaves no row and no
  file.
* **Verification.** Every content read re-hashes the file. A mismatch or missing file is reported or refused and
  never repaired.
* **Immutability.** There is no update or delete path. Triggers from migration 0007 enforce the same in SQLite.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import and_, func, or_, select, update

from app.db.engine import Database
from app.db.models import (
    SNAPSHOT_CONTENT_TYPES, SNAPSHOT_FILE_MAX_BYTES, SNAPSHOT_FILE_TYPES, SNAPSHOT_TEXT_MAX_BYTES,
    SNAPSHOT_TEXT_TYPES, SOURCE_CATEGORIES, SOURCE_KINDS, SOURCE_RIGHTS_STATUSES, Project, Source, SourceSnapshot,
    utc_now,
)
from app.research.common import (
    ResearchConflictError, ResearchNotFoundError, ResearchValidationError, SnapshotIntegrityError, canonical_sha256,
    clean_date, clean_text, clean_url, new_public_id, reject_credentials,
)
from app.runtime.atomic import atomic_create_bytes
from app.storage.paths import DataLayout

#: Official feeds that may ever be fetched automatically. Empty in M3.0: nothing is fetched.
FEED_ALLOWLIST: frozenset[str] = frozenset()
RETRIEVED_AT_FUTURE_TOLERANCE = timedelta(minutes=5)
_EXTENSIONS = {"text/plain": ".txt", "text/markdown": ".md", "text/html": ".html", "application/json": ".json",
               "application/pdf": ".pdf", "image/png": ".png", "image/jpeg": ".jpg"}
_MAGIC = {"application/pdf": (b"%PDF-",), "image/png": (b"\x89PNG\r\n\x1a\n",), "image/jpeg": (b"\xff\xd8\xff",)}
_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


# --------------------------------------------------------------------------- inputs and views

@dataclass(frozen=True)
class SourceInput:
    kind: str
    title: str
    source_category: str
    rights_status: str
    url: str | None = None
    terms_note: str | None = None
    publisher: str | None = None
    author: str | None = None
    published_on: str | None = None


@dataclass(frozen=True)
class SnapshotInput:
    content_type: str
    text: str | None = None
    content_base64: str | None = None
    original_filename: str | None = None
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
    original_filename: str | None
    retrieved_at: datetime | None
    capture_note: str | None
    is_latest: bool


@dataclass(frozen=True)
class SourceView:
    id: str
    project_id: str
    kind: str
    title: str
    url: str | None
    source_category: str
    rights_status: str
    terms_note: str | None
    publisher: str | None
    author: str | None
    published_on: str | None
    origin_policy: str
    status: str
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
    status: str  # verified | mismatch | missing
    recorded_sha256: str
    computed_sha256: str | None
    recorded_size_bytes: int
    computed_size_bytes: int | None


@dataclass(frozen=True)
class SnapshotContent:
    snapshot: SnapshotView
    encoding: str  # utf-8 | base64
    content: str


# --------------------------------------------------------------------------- validation

def validate_source(source: SourceInput) -> SourceInput:
    if source.kind not in SOURCE_KINDS:
        raise ResearchValidationError("kind is not a supported source kind")
    if source.source_category not in SOURCE_CATEGORIES:
        raise ResearchValidationError("source_category is not a supported category")
    if source.rights_status not in SOURCE_RIGHTS_STATUSES:
        raise ResearchValidationError("rights_status is not a supported rights status")
    clean = SourceInput(
        kind=source.kind,
        title=clean_text("title", source.title, required=True, maximum=300),  # type: ignore[arg-type]
        source_category=source.source_category,
        rights_status=source.rights_status,
        url=clean_url(source.url),
        terms_note=clean_text("terms_note", source.terms_note, required=False, maximum=1000, multiline=True),
        publisher=clean_text("publisher", source.publisher, required=False, maximum=300),
        author=clean_text("author", source.author, required=False, maximum=300),
        published_on=clean_date("published_on", source.published_on),
    )
    if clean.kind == "url" and clean.url is None:
        raise ResearchValidationError("url is required for a source of kind url")
    reject_credentials({"title": clean.title, "url": clean.url, "terms_note": clean.terms_note,
                        "publisher": clean.publisher, "author": clean.author})
    return clean


def _clean_filename(value: str | None) -> str | None:
    name = clean_text("original_filename", value, required=False, maximum=255)
    if name is None:
        return None
    stem = name.split(".")[0].upper()
    if (any(ch in name for ch in '/\\:*?"<>|') or name in (".", "..") or ".." in name or name.endswith((" ", "."))
            or stem in _WINDOWS_RESERVED):
        raise ResearchValidationError("original_filename must be a plain file name (display only, never a path)")
    return name


def validate_snapshot(snapshot: SnapshotInput, *, now: datetime) -> tuple[SnapshotInput, bytes, str]:
    """Validate a capture; return the clean input, the exact bytes to store and the capture method."""
    if snapshot.content_type not in SNAPSHOT_CONTENT_TYPES:
        raise ResearchValidationError("content_type is not a supported content type")
    if (snapshot.text is None) == (snapshot.content_base64 is None):
        raise ResearchValidationError("exactly one of text and content_base64 is required")
    if snapshot.content_type in SNAPSHOT_TEXT_TYPES:
        if snapshot.text is None:
            raise ResearchValidationError(f"{snapshot.content_type} content must be sent as text")
        if snapshot.text == "" or "\x00" in snapshot.text:
            raise ResearchValidationError("text must be non-empty and must not contain NUL characters")
        try:
            data = snapshot.text.encode("utf-8")  # exact representation: no newline or Unicode normalisation
        except UnicodeEncodeError:
            raise ResearchValidationError("text must be valid Unicode") from None
        if len(data) > SNAPSHOT_TEXT_MAX_BYTES:
            raise ResearchValidationError(f"text must be at most {SNAPSHOT_TEXT_MAX_BYTES} bytes as UTF-8")
        if snapshot.content_type == "application/json":
            try:
                json.loads(snapshot.text)
            except ValueError:
                raise ResearchValidationError("application/json content must be valid JSON") from None
        reject_credentials({"text": snapshot.text})
        method = "manual_text"
    else:
        if snapshot.content_base64 is None:
            raise ResearchValidationError(f"{snapshot.content_type} content must be sent as content_base64")
        if len(snapshot.content_base64) > (SNAPSHOT_FILE_MAX_BYTES * 4) // 3 + 8:
            raise ResearchValidationError(f"files must be at most {SNAPSHOT_FILE_MAX_BYTES} bytes")
        try:
            data = base64.b64decode(snapshot.content_base64, validate=True)
        except (binascii.Error, ValueError):
            raise ResearchValidationError("content_base64 is not valid base64") from None
        if not data or len(data) > SNAPSHOT_FILE_MAX_BYTES:
            raise ResearchValidationError(f"files must be 1 to {SNAPSHOT_FILE_MAX_BYTES} bytes")
        if not data.startswith(_MAGIC[snapshot.content_type]):
            raise ResearchValidationError("the file content does not match its content_type")
        method = "manual_file"
    retrieved_at = snapshot.retrieved_at
    if retrieved_at is not None:
        if retrieved_at.tzinfo is None or retrieved_at.utcoffset() is None:
            raise ResearchValidationError("retrieved_at must include a timezone")
        if retrieved_at > now + RETRIEVED_AT_FUTURE_TOLERANCE:
            raise ResearchValidationError("retrieved_at must not be in the future")
        retrieved_at = retrieved_at.astimezone(timezone.utc)
    note = clean_text("capture_note", snapshot.capture_note, required=False, maximum=1000, multiline=True)
    filename = _clean_filename(snapshot.original_filename)
    reject_credentials({"capture_note": note, "original_filename": filename})
    clean = SnapshotInput(content_type=snapshot.content_type, text=snapshot.text,
                          content_base64=snapshot.content_base64, original_filename=filename,
                          retrieved_at=retrieved_at, capture_note=note)
    return clean, data, method


def _snapshot_fingerprint(snapshot: SnapshotInput, data: bytes) -> dict[str, object]:
    return {"content_type": snapshot.content_type, "content_sha256": hashlib.sha256(data).hexdigest(),
            "original_filename": snapshot.original_filename, "capture_note": snapshot.capture_note,
            "retrieved_at": snapshot.retrieved_at.isoformat() if snapshot.retrieved_at else None}


# --------------------------------------------------------------------------- view helpers

def snapshot_view(row: SourceSnapshot, source_public_id: str, *, latest_version: int) -> SnapshotView:
    return SnapshotView(
        id=row.public_id, source_id=source_public_id, version=row.version, captured_at=row.captured_at,
        capture_method=row.capture_method, content_type=row.content_type, size_bytes=row.size_bytes,
        sha256=row.sha256, original_filename=row.original_filename, retrieved_at=row.retrieved_at,
        capture_note=row.capture_note, is_latest=row.version == latest_version,
    )


def _source_view(row: Source, project_public_id: str) -> SourceView:
    return SourceView(
        id=row.public_id, project_id=project_public_id, kind=row.kind, title=row.title, url=row.url,
        source_category=row.source_category, rights_status=row.rights_status, terms_note=row.terms_note,
        publisher=row.publisher, author=row.author, published_on=row.published_on, origin_policy=row.origin_policy,
        status=row.status, version=row.version, created_at=row.created_at, updated_at=row.updated_at,
        archived_at=row.archived_at,
    )


def latest_snapshot_version(session, source_id: int) -> int:
    return session.scalar(select(func.max(SourceSnapshot.version)).where(SourceSnapshot.source_id == source_id)) or 0


def read_artifact(layout: DataLayout, row: SourceSnapshot) -> bytes | None:
    """The stored bytes, or None when the file is missing. The path comes from the database and is contained."""
    path = layout.resolve_inside(row.artifact_path)
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def verified_bytes(layout: DataLayout, row: SourceSnapshot) -> bytes:
    data = read_artifact(layout, row)
    if data is None or len(data) != row.size_bytes or hashlib.sha256(data).hexdigest() != row.sha256:
        raise SnapshotIntegrityError("snapshot integrity check failed; the content is not served or used")
    return data


class SourceService:
    def __init__(self, database: Database, layout: DataLayout, *, clock: Callable[[], datetime] = utc_now,
                 id_factory: Callable[[], str] = new_public_id) -> None:
        self.database = database
        self.layout = layout
        self.clock = clock
        self.id_factory = id_factory

    # ------------------------------------------------------------------ session helpers

    @staticmethod
    def project(session, project_public_id: str) -> Project:
        row = session.scalars(select(Project).where(Project.public_id == project_public_id)).first()
        if row is None:
            raise ResearchNotFoundError("project not found")
        return row

    @staticmethod
    def source(session, source_public_id: str) -> tuple[Source, Project]:
        found = session.execute(select(Source, Project).join(Project, Project.id == Source.project_id)
                                .where(Source.public_id == source_public_id)).first()
        if found is None:
            raise ResearchNotFoundError("source not found")
        return found[0], found[1]

    @staticmethod
    def snapshot(session, snapshot_public_id: str) -> tuple[SourceSnapshot, Source]:
        found = session.execute(select(SourceSnapshot, Source).join(Source, Source.id == SourceSnapshot.source_id)
                                .where(SourceSnapshot.public_id == snapshot_public_id)).first()
        if found is None:
            raise ResearchNotFoundError("snapshot not found")
        return found[0], found[1]

    def _detail(self, session, source: Source, project: Project) -> SourceDetail:
        count = session.scalar(select(func.count()).select_from(SourceSnapshot)
                               .where(SourceSnapshot.source_id == source.id)) or 0
        latest = session.scalars(select(SourceSnapshot).where(SourceSnapshot.source_id == source.id)
                                 .order_by(SourceSnapshot.version.desc()).limit(1)).first()
        latest_view = snapshot_view(latest, source.public_id, latest_version=latest.version) if latest else None
        return SourceDetail(**vars(_source_view(source, project.public_id)), snapshot_count=count,
                            latest_snapshot=latest_view)

    def _store(self, session, written: list[Path], project: Project, source: Source, snapshot: SnapshotInput,
               data: bytes, method: str, *, version: int, now: datetime, idempotency_key: str | None,
               request_sha256: str | None) -> SourceSnapshot:
        public_id = self.id_factory()
        relative = (f"projects/{project.public_id}/research/sources/{source.public_id}/snapshots/"
                    f"{public_id}{_EXTENSIONS[snapshot.content_type]}")
        row = SourceSnapshot(
            public_id=public_id, source_id=source.id, version=version, captured_at=now, capture_method=method,
            content_type=snapshot.content_type, artifact_path=relative, size_bytes=len(data),
            sha256=hashlib.sha256(data).hexdigest(), original_filename=snapshot.original_filename,
            retrieved_at=snapshot.retrieved_at, capture_note=snapshot.capture_note,
            idempotency_key=idempotency_key, request_sha256=request_sha256,
        )
        session.add(row)
        session.flush()  # constraints checked before any file is written
        target = self.layout.resolve_inside(relative)
        atomic_create_bytes(target, data)  # create-only: FileExistsError rather than overwrite
        written.append(target)
        if hashlib.sha256(target.read_bytes()).hexdigest() != row.sha256:  # read-back verification
            raise SnapshotIntegrityError("the snapshot file did not verify after writing")
        return row

    def _write(self, operation):
        """Run ``operation(session, written)`` in one write transaction; remove its files if it fails."""
        written: list[Path] = []
        try:
            with self.database.write() as session:
                return operation(session, written)
        except BaseException:
            for path in written:  # never committed, never referenced: not evidence
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise

    # ------------------------------------------------------------------ admission and capture

    def admit(self, project_public_id: str, source: SourceInput, snapshot: SnapshotInput, *,
              idempotency_key: str | None = None) -> AdmissionResult:
        """Create a source and its snapshot version 1 atomically in an active project."""
        now = self.clock()
        clean_source = validate_source(source)
        clean_snapshot, data, method = validate_snapshot(snapshot, now=now)
        if clean_source.kind == "file" and method != "manual_file":
            raise ResearchValidationError("a source of kind file needs a file capture (content_base64)")
        digest = None
        if idempotency_key is not None:
            digest = canonical_sha256({"parent": project_public_id, "source": asdict(clean_source),
                                       "snapshot": _snapshot_fingerprint(clean_snapshot, data)})

        def operation(session, written):
            if idempotency_key is not None:
                existing = session.scalars(select(Source).where(Source.admission_idempotency_key == idempotency_key)).first()
                if existing is not None:
                    if existing.admission_request_sha256 != digest:
                        raise ResearchConflictError("this idempotency key was already used for a different admission")
                    project = session.get(Project, existing.project_id)
                    first = session.scalars(select(SourceSnapshot).where(
                        SourceSnapshot.source_id == existing.id, SourceSnapshot.version == 1)).one()
                    latest = latest_snapshot_version(session, existing.id)
                    return AdmissionResult(self._detail(session, existing, project),
                                           snapshot_view(first, existing.public_id, latest_version=latest), False)
            project = self.project(session, project_public_id)
            if project.status != "active":
                raise ResearchConflictError("sources cannot be admitted to an archived project")
            row = Source(
                public_id=self.id_factory(), project_id=project.id, kind=clean_source.kind, title=clean_source.title,
                url=clean_source.url, source_category=clean_source.source_category,
                rights_status=clean_source.rights_status, terms_note=clean_source.terms_note,
                publisher=clean_source.publisher, author=clean_source.author, published_on=clean_source.published_on,
                origin_policy="manual", status="active", version=1, created_at=now, updated_at=now, archived_at=None,
                admission_idempotency_key=idempotency_key, admission_request_sha256=digest,
            )
            session.add(row)
            session.flush()
            first = self._store(session, written, project, row, clean_snapshot, data, method, version=1, now=now,
                                idempotency_key=None, request_sha256=None)
            return AdmissionResult(self._detail(session, row, project),
                                   snapshot_view(first, row.public_id, latest_version=1), True)

        return self._write(operation)

    def capture(self, source_public_id: str, snapshot: SnapshotInput, *,
                idempotency_key: str | None = None) -> CaptureResult:
        """Append the next snapshot version. Earlier snapshots and files are never touched."""
        now = self.clock()
        clean_snapshot, data, method = validate_snapshot(snapshot, now=now)
        digest = None
        if idempotency_key is not None:
            digest = canonical_sha256({"parent": source_public_id,
                                       "snapshot": _snapshot_fingerprint(clean_snapshot, data)})

        def operation(session, written):
            if idempotency_key is not None:
                found = session.execute(select(SourceSnapshot, Source).join(Source, Source.id == SourceSnapshot.source_id)
                                        .where(SourceSnapshot.idempotency_key == idempotency_key)).first()
                if found is not None:
                    if found[0].request_sha256 != digest:
                        raise ResearchConflictError("this idempotency key was already used for a different capture")
                    latest = latest_snapshot_version(session, found[1].id)
                    return CaptureResult(snapshot_view(found[0], found[1].public_id, latest_version=latest), False)
            source, project = self.source(session, source_public_id)
            if source.status != "active":
                raise ResearchConflictError("an archived source cannot capture new snapshots")
            if project.status != "active":
                raise ResearchConflictError("sources of an archived project cannot capture new snapshots")
            version = latest_snapshot_version(session, source.id) + 1
            row = self._store(session, written, project, source, clean_snapshot, data, method, version=version,
                              now=now, idempotency_key=idempotency_key, request_sha256=digest)
            return CaptureResult(snapshot_view(row, source.public_id, latest_version=version), True)

        return self._write(operation)

    # ------------------------------------------------------------------ reads

    def list_sources(self, project_public_id: str, *, status: str | None = None, limit: int = 50,
                     after: tuple[datetime, str] | None = None) -> SourcePage:
        if not 1 <= limit <= 200:
            raise ResearchValidationError("limit must be between 1 and 200")
        with self.database.read() as session:
            project = self.project(session, project_public_id)
            query = (select(Source).where(Source.project_id == project.id)
                     .order_by(Source.created_at.desc(), Source.public_id.desc()).limit(limit + 1))
            if status is not None:
                query = query.where(Source.status == status)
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
            source, project = self.source(session, source_public_id)
            return self._detail(session, source, project)

    def list_snapshots(self, source_public_id: str, *, limit: int = 50,
                       after_version: int | None = None) -> SnapshotPage:
        if not 1 <= limit <= 200:
            raise ResearchValidationError("limit must be between 1 and 200")
        with self.database.read() as session:
            source, _project = self.source(session, source_public_id)
            latest = latest_snapshot_version(session, source.id)
            query = (select(SourceSnapshot).where(SourceSnapshot.source_id == source.id)
                     .order_by(SourceSnapshot.version).limit(limit + 1))
            if after_version is not None:
                query = query.where(SourceSnapshot.version > after_version)
            rows = list(session.scalars(query))
        more = len(rows) > limit
        rows = rows[:limit]
        return SnapshotPage([snapshot_view(row, source.public_id, latest_version=latest) for row in rows],
                            rows[-1].version if more else None)

    def get_snapshot(self, snapshot_public_id: str) -> SnapshotView:
        with self.database.read() as session:
            row, source = self.snapshot(session, snapshot_public_id)
            return snapshot_view(row, source.public_id, latest_version=latest_snapshot_version(session, source.id))

    def verify(self, snapshot_public_id: str) -> IntegrityReport:
        """Recompute SHA-256 and size from the stored file. Reports mismatch or missing; never repairs."""
        with self.database.read() as session:
            row, _source = self.snapshot(session, snapshot_public_id)
        data = read_artifact(self.layout, row)
        if data is None:
            return IntegrityReport(row.public_id, "missing", row.sha256, None, row.size_bytes, None)
        computed = hashlib.sha256(data).hexdigest()
        ok = computed == row.sha256 and len(data) == row.size_bytes
        return IntegrityReport(row.public_id, "verified" if ok else "mismatch", row.sha256, computed,
                               row.size_bytes, len(data))

    def content(self, snapshot_public_id: str) -> SnapshotContent:
        """Verified content: UTF-8 text for text types, base64 for files. Corrupted or missing content raises."""
        with self.database.read() as session:
            row, source = self.snapshot(session, snapshot_public_id)
            view = snapshot_view(row, source.public_id, latest_version=latest_snapshot_version(session, source.id))
        data = verified_bytes(self.layout, row)
        if row.content_type in SNAPSHOT_FILE_TYPES:
            return SnapshotContent(view, "base64", base64.b64encode(data).decode("ascii"))
        return SnapshotContent(view, "utf-8", data.decode("utf-8"))

    # ------------------------------------------------------------------ lifecycle

    def archive(self, source_public_id: str, *, expected_version: int) -> SourceDetail:
        return self._compare_and_set(source_public_id, expected_version,
                                     {"status": "archived", "archived_at": self.clock()}, require="active",
                                     verb="archived")

    def unarchive(self, source_public_id: str, *, expected_version: int) -> SourceDetail:
        return self._compare_and_set(source_public_id, expected_version, {"status": "active", "archived_at": None},
                                     require="archived", verb="unarchived")

    def _compare_and_set(self, source_public_id: str, expected_version: int, values: dict[str, object], *,
                         require: str, verb: str) -> SourceDetail:
        with self.database.write() as session:
            source, project = self.source(session, source_public_id)
            if source.version != expected_version:
                raise ResearchConflictError(
                    f"source changed since it was read (version {source.version}, expected {expected_version})")
            if source.status != require:
                raise ResearchConflictError(f"a source that is {source.status} cannot be {verb}")
            session.execute(update(Source)
                            .where(Source.id == source.id, Source.version == expected_version, Source.status == require)
                            .values(**values, version=Source.version + 1, updated_at=self.clock())
                            .execution_options(synchronize_session=False))
            session.expire(source)
            return self._detail(session, session.get(Source, source.id), project)
