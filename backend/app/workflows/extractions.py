"""Persistence for snapshot text extractions (M3.1 spec §7, §10.2).

This module stores and verifies extraction records; it does **not** run an extractor. The caller passes the bytes an
extractor produced (in M3.1-C that is stage step ``2-assemble``). Integration of the M3.1-B extractor and of the
re-derivation check is deferred until the M3.1-B audit findings are fixed, so :class:`ExtractionIntegrity` reports
``derivation = "not_checked"`` and nothing here imports ``extract_html`` or ``evidence``.

Guarantees:

* one record per ``(snapshot, extractor)``; a repeated request with identical bytes reuses it, different bytes are
  refused (an extraction is never replaced or mutated; a new extractor version makes a new record);
* the raw snapshot must verify (SHA-256 and size) when the extraction is recorded, and the record binds the raw hash
  (``snapshot_sha256``);
* the artifact is written create-only under ``projects/<project>/research/sources/<source>/extractions/`` with a path
  built from public IDs, read back and verified; a failed transaction removes only the file it created;
* the record row is immutable (trigger, migration 0008).
"""

from __future__ import annotations

import hashlib
import re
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
from app.research.sources import verified_bytes
from app.runtime.atomic import atomic_create_bytes
from app.storage.paths import DataLayout

EXTRACTOR_NAME = re.compile(r"^[a-z0-9-]{1,32}/[1-9][0-9]{0,5}$")
#: Extraction is defined for HTML captures only; other text types are used as raw text (spec §10.2).
EXTRACTABLE_CONTENT_TYPES = frozenset({"text/html"})


def extraction_path(project_public_id: str, source_public_id: str, snapshot_public_id: str, extractor: str) -> str:
    return (f"projects/{project_public_id}/research/sources/{source_public_id}/extractions/"
            f"{snapshot_public_id}.{extractor.replace('/', '-')}.txt")


@dataclass(frozen=True)
class ExtractionIntegrity:
    status: str  # verified | mismatch | missing
    snapshot_binding: str  # matches | mismatch: the raw snapshot's current hash vs the recorded one
    derivation: str  # not_checked until the extractor integration (deferred)
    computed_sha256: str | None
    computed_size_bytes: int | None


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
    #: The verified text, or None when the artifact does not verify (never served unverified).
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


def verified_extraction(layout: DataLayout, row: SnapshotExtraction, snapshot: SourceSnapshot) -> bytes:
    """The artifact bytes, only if they match the record and the record is bound to the snapshot's current hash."""
    data = read_extraction(layout, row)
    if data is None or len(data) != row.size_bytes or hashlib.sha256(data).hexdigest() != row.sha256 \
            or row.snapshot_sha256 != snapshot.sha256:
        raise SnapshotIntegrityError("extraction integrity check failed; it is not served or used")
    return data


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

    def record(self, snapshot_public_id: str, *, extractor: str, data: bytes, truncated: bool) -> RecordResult:
        if not isinstance(extractor, str) or not EXTRACTOR_NAME.match(extractor):
            raise ResearchValidationError("extractor must be '<name>/<version>'")
        if not isinstance(data, bytes):
            raise ResearchValidationError("extraction data must be bytes")
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            raise ResearchValidationError("extraction data must be UTF-8 text") from None
        digest = hashlib.sha256(data).hexdigest()
        written: list[Path] = []
        try:
            with self.database.write() as session:
                snapshot, source, project = self._snapshot(session, snapshot_public_id)
                if snapshot.content_type not in EXTRACTABLE_CONTENT_TYPES:
                    raise ResearchValidationError("extractions are only recorded for text/html snapshots")
                try:
                    verified_bytes(self.layout, snapshot)
                except SnapshotIntegrityError:
                    raise ResearchConflictError("the snapshot fails its integrity check") from None
                existing = session.scalars(select(SnapshotExtraction).where(
                    SnapshotExtraction.snapshot_id == snapshot.id, SnapshotExtraction.extractor == extractor)).first()
                if existing is not None:
                    try:
                        verified_extraction(self.layout, existing, snapshot)
                    except SnapshotIntegrityError:
                        raise ResearchConflictError("the existing extraction fails its integrity check; it is never "
                                                    "replaced automatically") from None
                    if existing.sha256 != digest or bool(existing.truncated) != bool(truncated):
                        raise ResearchConflictError("an extraction by this extractor already exists with different "
                                                    "content; extractions are never replaced")
                    return RecordResult(_view(existing, snapshot, source), False)
                public_id = self.id_factory()
                relative = extraction_path(project.public_id, source.public_id, snapshot.public_id, extractor)
                row = SnapshotExtraction(public_id=public_id, snapshot_id=snapshot.id, snapshot_sha256=snapshot.sha256,
                                         extractor=extractor, artifact_path=relative, sha256=digest,
                                         size_bytes=len(data), truncated=1 if truncated else 0,
                                         created_at=self.clock())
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
                if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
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
        """Read-only: metadata, integrity and (only when verified) the text."""
        with self.database.read() as session:
            found = session.execute(select(SnapshotExtraction, SourceSnapshot, Source)
                                    .join(SourceSnapshot, SourceSnapshot.id == SnapshotExtraction.snapshot_id)
                                    .join(Source, Source.id == SourceSnapshot.source_id)
                                    .where(SnapshotExtraction.public_id == extraction_public_id)).first()
            if found is None:
                raise ResearchNotFoundError("extraction not found")
            row, snapshot, source = found
        data = read_extraction(self.layout, row)
        computed = None if data is None else hashlib.sha256(data).hexdigest()
        if data is None:
            status = "missing"
        else:
            status = "verified" if computed == row.sha256 and len(data) == row.size_bytes else "mismatch"
        binding = "matches" if row.snapshot_sha256 == snapshot.sha256 else "mismatch"
        integrity = ExtractionIntegrity(status, binding, "not_checked", computed, None if data is None else len(data))
        text = data.decode("utf-8") if status == "verified" and binding == "matches" else None
        return ExtractionDetail(**vars(_view(row, snapshot, source)), integrity=integrity, text=text)


__all__ = ["EXTRACTABLE_CONTENT_TYPES", "ExtractionDetail", "ExtractionIntegrity", "ExtractionService",
           "ExtractionView", "RecordResult", "extraction_path", "read_extraction", "verified_extraction"]
