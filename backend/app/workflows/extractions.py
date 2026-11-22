"""Snapshot text extractions: derivation, create-only persistence and verification (M3.1 spec §7, §10.2, §10.3).

:meth:`ExtractionService.extract` runs a versioned extractor (``EXTRACTORS``, ``html-text/1``) on the **verified**
raw bytes of a ``text/html`` snapshot and records the exact output. Callers never supply extraction bytes, so every
record is a derivation of its raw snapshot.

Guarantees:

* one record per ``(snapshot, extractor)``. A repeated request reuses the record after verifying it in full; a record
  that no longer verifies is refused and is never replaced or mutated (a new extractor version makes a new record);
* the record binds the raw snapshot hash (``snapshot_sha256``) and stores the extraction's SHA-256, size and
  truncation flag;
* the artifact is written create-only under ``projects/<project>/research/sources/<source>/extractions/`` with a path
  built from public IDs, read back and verified; a failed transaction removes only the file it created;
* the record row is immutable (trigger, migration 0008).

:func:`verify_extraction` reports four independent facts, all read-only: the raw snapshot's integrity, the artifact's
integrity against the record, the binding of the record to the snapshot's hash, and the derivation (re-running the
recorded extractor on the verified raw bytes reproduces the recorded SHA-256 and size). The extracted text is served
only when all four verify.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy import select

from app.db.engine import Database
from app.db.models import Project, SnapshotExtraction, Source, SourceSnapshot, utc_now
from app.research.common import (
    ResearchConflictError, ResearchNotFoundError, ResearchValidationError, SnapshotIntegrityError, new_public_id,
)
from app.research.sources import read_artifact
from app.runtime.atomic import atomic_create_bytes
from app.storage.paths import DataLayout
from app.workflows.extract_html import EXTRACTOR_ID, EXTRACTORS, ExtractionError

#: Extraction is defined for HTML captures only; other text types are used as raw text (spec §10.2).
EXTRACTABLE_CONTENT_TYPES = frozenset({"text/html"})


def extraction_path(project_public_id: str, source_public_id: str, snapshot_public_id: str, extractor: str) -> str:
    return (f"projects/{project_public_id}/research/sources/{source_public_id}/extractions/"
            f"{snapshot_public_id}.{extractor.replace('/', '-')}.txt")


@dataclass(frozen=True)
class ExtractionIntegrity:
    #: The extraction artifact against its record: verified | mismatch | missing.
    status: str
    #: The record's ``snapshot_sha256`` against the snapshot's recorded hash: matches | mismatch.
    snapshot_binding: str
    #: The raw snapshot file against its recorded SHA-256 and size: verified | mismatch | missing.
    raw_snapshot: str
    #: Re-running the recorded extractor on the verified raw bytes reproduces the recorded SHA-256 and size:
    #: verified | mismatch; ``not_checked`` only when the raw snapshot itself does not verify.
    derivation: str
    computed_sha256: str | None
    computed_size_bytes: int | None

    @property
    def valid(self) -> bool:
        return (self.status == "verified" and self.snapshot_binding == "matches"
                and self.raw_snapshot == "verified" and self.derivation == "verified")


@dataclass(frozen=True)
class ExtractionView:
    id: str
    snapshot_id: str
    source_id: str
    snapshot_sha256: str
    extractor: str
    sha256: str
    size_bytes: int
    truncated: bool
    created_at: datetime


@dataclass(frozen=True)
class ExtractionDetail(ExtractionView):
    integrity: ExtractionIntegrity
    #: The verified text, or None unless every integrity fact verifies (never served unverified).
    text: str | None


@dataclass(frozen=True)
class RecordResult:
    extraction: ExtractionView
    created: bool


def _view(row: SnapshotExtraction, snapshot: SourceSnapshot, source: Source) -> ExtractionView:
    return ExtractionView(row.public_id, snapshot.public_id, source.public_id, row.snapshot_sha256, row.extractor,
                          row.sha256, row.size_bytes, bool(row.truncated), row.created_at)


def read_extraction(layout: DataLayout, row: SnapshotExtraction) -> bytes | None:
    try:
        return layout.resolve_inside(row.artifact_path).read_bytes()
    except FileNotFoundError:
        return None


def _matches(data: bytes | None, sha256: str, size_bytes: int) -> bool:
    return data is not None and len(data) == size_bytes and hashlib.sha256(data).hexdigest() == sha256


def verify_extraction(layout: DataLayout, row: SnapshotExtraction,
                      snapshot: SourceSnapshot) -> tuple[ExtractionIntegrity, bytes | None, bytes | None]:
    """Read-only verification. Returns the integrity facts, the artifact bytes and the raw bytes (each None when the
    file is missing)."""
    data = read_extraction(layout, row)
    status = "missing" if data is None else ("verified" if _matches(data, row.sha256, row.size_bytes) else "mismatch")
    binding = "matches" if row.snapshot_sha256 == snapshot.sha256 else "mismatch"
    raw = read_artifact(layout, snapshot)
    raw_status = "missing" if raw is None else (
        "verified" if _matches(raw, snapshot.sha256, snapshot.size_bytes) else "mismatch")
    derivation = "not_checked"
    if raw_status == "verified":
        extractor = EXTRACTORS.get(row.extractor)
        derivation = "mismatch"
        if extractor is not None and snapshot.content_type in EXTRACTABLE_CONTENT_TYPES:
            try:
                derived = extractor(raw)
            except ExtractionError:
                derived = None
            if derived is not None and _matches(derived.data, row.sha256, row.size_bytes) \
                    and bool(derived.truncated) == bool(row.truncated):
                derivation = "verified"
    integrity = ExtractionIntegrity(status, binding, raw_status, derivation,
                                    None if data is None else hashlib.sha256(data).hexdigest(),
                                    None if data is None else len(data))
    return integrity, data, raw


def verified_extraction(layout: DataLayout, row: SnapshotExtraction, snapshot: SourceSnapshot) -> bytes:
    """The artifact bytes, only when every integrity fact verifies."""
    integrity, data, _raw = verify_extraction(layout, row, snapshot)
    if not integrity.valid:
        raise SnapshotIntegrityError("extraction integrity check failed; it is not served or used")
    return data  # type: ignore[return-value]


class ExtractionService:
    def __init__(self, database: Database, layout: DataLayout, *, clock: Callable[[], datetime] = utc_now,
                 id_factory: Callable[[], str] = new_public_id) -> None:
        self.database = database
        self.layout = layout
        self.clock = clock
        self.id_factory = id_factory

    @staticmethod
    def _snapshot(session, snapshot_public_id: str) -> tuple[SourceSnapshot, Source, Project]:
        found = session.execute(select(SourceSnapshot, Source, Project)
                                .join(Source, Source.id == SourceSnapshot.source_id)
                                .join(Project, Project.id == Source.project_id)
                                .where(SourceSnapshot.public_id == snapshot_public_id)).first()
        if found is None:
            raise ResearchNotFoundError("snapshot not found")
        return found[0], found[1], found[2]

    def extract(self, snapshot_public_id: str, *, extractor: str = EXTRACTOR_ID) -> RecordResult:
        """Derive and record (or reuse) the extraction of one verified ``text/html`` snapshot."""
        function = EXTRACTORS.get(extractor)
        if function is None:
            raise ResearchValidationError("extractor is not a supported extractor version")
        written: list[Path] = []
        try:
            with self.database.write() as session:
                snapshot, source, project = self._snapshot(session, snapshot_public_id)
                if snapshot.content_type not in EXTRACTABLE_CONTENT_TYPES:
                    raise ResearchValidationError("extractions are only made for text/html snapshots")
                raw = read_artifact(self.layout, snapshot)
                if not _matches(raw, snapshot.sha256, snapshot.size_bytes):
                    raise ResearchConflictError("the snapshot fails its integrity check")
                existing = session.scalars(select(SnapshotExtraction).where(
                    SnapshotExtraction.snapshot_id == snapshot.id, SnapshotExtraction.extractor == extractor)).first()
                if existing is not None:
                    integrity, _data, _raw = verify_extraction(self.layout, existing, snapshot)
                    if not integrity.valid:
                        raise ResearchConflictError("the existing extraction fails its integrity check; it is never "
                                                    "replaced automatically")
                    return RecordResult(_view(existing, snapshot, source), False)
                try:
                    result = function(raw)
                except ExtractionError:
                    raise ResearchValidationError("the HTML snapshot cannot be extracted (not UTF-8)") from None
                data = result.data
                relative = extraction_path(project.public_id, source.public_id, snapshot.public_id, extractor)
                row = SnapshotExtraction(public_id=self.id_factory(), snapshot_id=snapshot.id,
                                         snapshot_sha256=snapshot.sha256, extractor=extractor, artifact_path=relative,
                                         sha256=result.sha256, size_bytes=result.size_bytes,
                                         truncated=1 if result.truncated else 0, created_at=self.clock())
                session.add(row)
                session.flush()  # constraints checked before any file is written
                target = self.layout.resolve_inside(relative)
                try:
                    atomic_create_bytes(target, data)  # create-only
                    written.append(target)
                except FileExistsError:
                    # A file left by an earlier, uncommitted attempt: accept it only if it is byte-identical.
                    if target.read_bytes() != data:
                        raise ResearchConflictError("an unrecorded extraction file with different content exists; "
                                                    "it is never overwritten") from None
                if hashlib.sha256(target.read_bytes()).hexdigest() != result.sha256:
                    raise SnapshotIntegrityError("the extraction file did not verify after writing")
                return RecordResult(_view(row, snapshot, source), True)
        except BaseException:
            for path in written:  # never committed, never referenced
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise

    def get(self, extraction_public_id: str) -> ExtractionDetail:
        """Read-only: metadata, integrity and (only when every fact verifies) the text."""
        with self.database.read() as session:
            found = session.execute(select(SnapshotExtraction, SourceSnapshot, Source)
                                    .join(SourceSnapshot, SourceSnapshot.id == SnapshotExtraction.snapshot_id)
                                    .join(Source, Source.id == SourceSnapshot.source_id)
                                    .where(SnapshotExtraction.public_id == extraction_public_id)).first()
            if found is None:
                raise ResearchNotFoundError("extraction not found")
            row, snapshot, source = found
        integrity, data, _raw = verify_extraction(self.layout, row, snapshot)
        text = data.decode("utf-8") if integrity.valid and data is not None else None
        return ExtractionDetail(**vars(_view(row, snapshot, source)), integrity=integrity, text=text)


__all__ = ["EXTRACTABLE_CONTENT_TYPES", "ExtractionDetail", "ExtractionIntegrity", "ExtractionService",
           "ExtractionView", "RecordResult", "extraction_path", "read_extraction", "verified_extraction",
           "verify_extraction"]
