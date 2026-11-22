"""Research packages, evidence-linked claims and package approvals (M3.0-B; blueprint §8, §9, §10).

* A package version is an immutable, complete statement: topic, summary, and ordered claims with evidence.
  ``content_sha256`` is the canonical hash (``docs/roadmap/M3_0_B_API_CONTRACT.md`` §4), which covers every
  cited snapshot's hash.
* Evidence must cite a snapshot of the same project that verifies when cited, through a locator checked
  deterministically against the stored content. Dispositions come from the human; ``supported`` and
  ``contradicted`` need matching evidence. No model is involved.
* Approvals are append-only and bound to the exact ``content_sha256``. Review state is computed on every read,
  so a superseded or upstream-changed version never silently stays approved.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import and_, func, or_, select

from app.db.engine import Database
from app.db.models import (
    CLAIM_CRITICALITIES, CLAIM_DISPOSITIONS, EVIDENCE_LOCATOR_TYPES, EVIDENCE_RELATIONS, SNAPSHOT_TEXT_TYPES,
    Approval, Claim, ClaimEvidence, Project, ResearchPackage, ResearchPackageVersion, SnapshotExtraction, Source,
    SourceSnapshot, utc_now,
)
from app.workflows.evidence import ExtractedEvidenceError, ExtractionRecord, verify_extract_quote
from app.workflows.extractions import read_extraction, verify_extraction
from app.research.common import (
    ResearchConflictError, ResearchNotFoundError, ResearchValidationError, SnapshotIntegrityError, canonical_sha256,
    clean_text, new_public_id, reject_credentials,
)
from app.research.sources import latest_snapshot_version, verified_bytes
from app.storage.paths import DataLayout

MAX_CLAIMS = 200
MAX_EVIDENCE = 20
REVIEWER = "local_user"
#: Locators checked against the stored bytes when cited. ``page`` and ``section`` are NOT verified: there is no PDF
#: parser (no page count is read) and a section name has no machine-checkable anchor. They are stored as the human's
#: citation and reported with ``locator_verified = false`` (M3.0-B audit condition; see ``locator_verified``).
VERIFIED_LOCATOR_TYPES = frozenset({"text_quote", "char_range", "extract_quote"})


def locator_verified(locator_type: str) -> bool:
    """Whether a stored locator was checked against content when it was cited. ``page`` locators are only checked
    to be a positive integer on a PDF snapshot, never against the PDF's actual page count."""
    return locator_type in VERIFIED_LOCATOR_TYPES


# --------------------------------------------------------------------------- inputs and views

@dataclass(frozen=True)
class EvidenceInput:
    snapshot_id: str
    relation: str
    locator_type: str
    locator: str
    #: ``extract_quote`` only: the public ID of the extraction (of ``snapshot_id``) the quote occurs in.
    extraction_id: str | None = None


@dataclass(frozen=True)
class ClaimInput:
    statement: str
    criticality: str
    disposition: str
    evidence: list[EvidenceInput] = field(default_factory=list)


@dataclass(frozen=True)
class ReviewView:
    state: str  # draft | approved | rejected | stale
    is_latest: bool
    decided_at: datetime | None
    stale_reasons: list[str]


@dataclass(frozen=True)
class ApprovalView:
    id: str
    decision: str
    target_sha256: str
    reviewer: str
    note: str | None
    decided_at: datetime


@dataclass(frozen=True)
class EvidenceView:
    id: str
    snapshot_id: str
    source_id: str
    snapshot_sha256: str
    relation: str
    locator_type: str
    locator: str
    excerpt_sha256: str | None
    snapshot_is_latest: bool
    #: False for ``page`` and ``section`` (not verifiable against content); see :func:`locator_verified`.
    locator_verified: bool = False
    #: ``extract_quote`` only: the public ID and SHA-256 of the extraction the quote was verified against.
    extraction_id: str | None = None
    extraction_sha256: str | None = None


@dataclass(frozen=True)
class ClaimView:
    id: str
    ordinal: int
    statement: str
    criticality: str
    disposition: str
    evidence: list[EvidenceView]
    package_version_id: str
    package_id: str


@dataclass(frozen=True)
class VersionSummaryView:
    id: str
    package_id: str
    version: int
    topic: str
    content_sha256: str
    claim_count: int
    unresolved_critical_count: int
    created_at: datetime
    review: ReviewView


@dataclass(frozen=True)
class VersionView(VersionSummaryView):
    summary: str | None
    claims: list[ClaimView]
    approvals: list[ApprovalView]


@dataclass(frozen=True)
class PackageView:
    id: str
    project_id: str
    title: str
    created_at: datetime
    version_count: int
    latest_version_id: str | None


@dataclass(frozen=True)
class PackageDetailView(PackageView):
    latest_version: VersionSummaryView | None


# --------------------------------------------------------------------------- review state (shared with plans)

def approvals_for(session, *, package_version_id: int | None = None, plan_version_id: int | None = None) -> list[Approval]:
    column = Approval.package_version_id if package_version_id is not None else Approval.plan_version_id
    target = package_version_id if package_version_id is not None else plan_version_id
    return list(session.scalars(select(Approval).where(column == target).order_by(Approval.decided_at, Approval.id)))


def approval_view(row: Approval) -> ApprovalView:
    return ApprovalView(row.public_id, row.decision, row.target_sha256, row.reviewer, row.note, row.decided_at)


def resolve_state(last: Approval | None, reasons: list[str]) -> str:
    """Precedence: a human rejection, then staleness, then approval, then draft."""
    if last is not None and last.decision == "rejected":
        return "rejected"
    if reasons:
        return "stale"
    if last is not None and last.decision == "approved":
        return "approved"
    return "draft"


def package_version_review(session, version: ResearchPackageVersion, layout: DataLayout) -> ReviewView:
    """Review state on read. ``layout`` is required: extracted evidence is re-verified against its files (spec §10.3),
    so a version citing an extraction that fails any integrity check is stale and cannot be approved."""
    latest = session.scalar(select(func.max(ResearchPackageVersion.version))
                            .where(ResearchPackageVersion.package_id == version.package_id)) or version.version
    is_latest = version.version == latest
    reasons: list[str] = [] if is_latest else ["newer package version exists"]
    cited = session.execute(
        select(SourceSnapshot.public_id, SourceSnapshot.version, SourceSnapshot.source_id)
        .join(ClaimEvidence, ClaimEvidence.snapshot_id == SourceSnapshot.id)
        .join(Claim, Claim.id == ClaimEvidence.claim_id)
        .where(Claim.package_version_id == version.id)
        .distinct()
    ).all()
    for public_id, snapshot_version, source_id in sorted(cited):
        if latest_snapshot_version(session, source_id) > snapshot_version:
            reasons.append(f"cited snapshot {public_id} was superseded by a newer capture of its source")
    extracted = session.execute(
        select(SnapshotExtraction, SourceSnapshot, ClaimEvidence.extraction_sha256)
        .join(ClaimEvidence, ClaimEvidence.extraction_id == SnapshotExtraction.id)
        .join(SourceSnapshot, SourceSnapshot.id == SnapshotExtraction.snapshot_id)
        .join(Claim, Claim.id == ClaimEvidence.claim_id)
        .where(Claim.package_version_id == version.id)
        .distinct()
    ).all()
    for extraction, snapshot, cited_sha256 in sorted(extracted, key=lambda row: row[0].public_id):
        integrity, _data, _raw = verify_extraction(layout, extraction, snapshot)
        if not integrity.valid or cited_sha256 != extraction.sha256:
            reasons.append(f"extraction {extraction.public_id} failed integrity")
    history = approvals_for(session, package_version_id=version.id)
    last = history[-1] if history else None
    return ReviewView(resolve_state(last, reasons), is_latest, last.decided_at if last else None, reasons)


# --------------------------------------------------------------------------- validation

def _canonical_evidence(item: EvidenceInput, snapshot: SourceSnapshot, locator: str, excerpt: str | None,
                        extraction: SnapshotExtraction | None) -> dict:
    """The M3.0-B canonical evidence object. Raw evidence is byte-identical to M3.0-B; ``extract_quote`` adds exactly
    ``extractor`` and ``extraction_sha256`` (spec §10.3)."""
    value = {"snapshot_id": snapshot.public_id, "snapshot_sha256": snapshot.sha256, "relation": item.relation,
             "locator_type": item.locator_type, "locator": locator, "excerpt_sha256": excerpt}
    if extraction is not None:
        value["extractor"] = extraction.extractor
        value["extraction_sha256"] = extraction.sha256
    return value


def _validate_claims(claims: list[ClaimInput]) -> list[ClaimInput]:
    if len(claims) > MAX_CLAIMS:
        raise ResearchValidationError(f"a package version may have at most {MAX_CLAIMS} claims")
    clean: list[ClaimInput] = []
    for index, claim in enumerate(claims, start=1):
        where = f"claims[{index}]"
        statement = clean_text(f"{where}.statement", claim.statement, required=True, maximum=1000, multiline=True)
        if claim.criticality not in CLAIM_CRITICALITIES:
            raise ResearchValidationError(f"{where}.criticality is not supported")
        if claim.disposition not in CLAIM_DISPOSITIONS:
            raise ResearchValidationError(f"{where}.disposition is not supported")
        if len(claim.evidence) > MAX_EVIDENCE:
            raise ResearchValidationError(f"{where} may cite at most {MAX_EVIDENCE} evidence items")
        for position, item in enumerate(claim.evidence, start=1):
            if item.relation not in EVIDENCE_RELATIONS:
                raise ResearchValidationError(f"{where}.evidence[{position}].relation is not supported")
            if item.locator_type not in EVIDENCE_LOCATOR_TYPES:
                raise ResearchValidationError(f"{where}.evidence[{position}].locator_type is not supported")
            if (item.locator_type == "extract_quote") != (item.extraction_id is not None):
                raise ResearchValidationError(
                    f"{where}.evidence[{position}]: extraction_id is required for extract_quote and only allowed "
                    "there")
        relations = {item.relation for item in claim.evidence}
        if claim.disposition == "supported" and "supports" not in relations:
            raise ResearchValidationError(f"{where} is supported but cites no supporting evidence")
        if claim.disposition == "contradicted" and "contradicts" not in relations:
            raise ResearchValidationError(f"{where} is contradicted but cites no contradicting evidence")
        reject_credentials({f"{where}.statement": statement})
        clean.append(ClaimInput(statement, claim.criticality, claim.disposition, list(claim.evidence)))  # type: ignore[arg-type]
    return clean


def _check_locator(where: str, item: EvidenceInput, snapshot: SourceSnapshot, data: bytes) -> tuple[str, str | None]:
    """Validate a locator against the verified stored content; return (locator, excerpt_sha256)."""
    locator = item.locator.strip() if item.locator_type in ("page", "section", "char_range") else item.locator
    if not locator:
        raise ResearchValidationError(f"{where}.locator is required")
    reject_credentials({f"{where}.locator": locator})
    is_text = snapshot.content_type in SNAPSHOT_TEXT_TYPES
    if item.locator_type == "text_quote":
        if not is_text:
            raise ResearchValidationError(f"{where}: text_quote locators need a text snapshot")
        if len(locator) > 2000:
            raise ResearchValidationError(f"{where}.locator must be at most 2000 characters")
        if locator not in data.decode("utf-8"):
            raise ResearchValidationError(f"{where}: the quoted text does not occur in the cited snapshot")
        return locator, hashlib.sha256(locator.encode("utf-8")).hexdigest()
    if item.locator_type == "char_range":
        if not is_text:
            raise ResearchValidationError(f"{where}: char_range locators need a text snapshot")
        start_text, separator, end_text = locator.partition(":")
        if not (separator and start_text.isdigit() and end_text.isdigit()):
            raise ResearchValidationError(f"{where}.locator must be '<start>:<end>'")
        start, end = int(start_text), int(end_text)
        text = data.decode("utf-8")
        if not 0 <= start < end <= len(text):
            raise ResearchValidationError(f"{where}: the character range is outside the cited snapshot")
        return f"{start}:{end}", hashlib.sha256(text[start:end].encode("utf-8")).hexdigest()
    if item.locator_type == "page":
        if snapshot.content_type != "application/pdf":
            raise ResearchValidationError(f"{where}: page locators need a PDF snapshot")
        if not locator.isdigit() or int(locator) < 1:
            raise ResearchValidationError(f"{where}.locator must be a page number of at least 1")
        return str(int(locator)), None
    if len(locator) > 200:  # section
        raise ResearchValidationError(f"{where}.locator must be at most 200 characters")
    clean_text(f"{where}.locator", locator, required=True, maximum=200)
    return locator, None


_EXTRACTION_INTEGRITY_CODES = frozenset({"raw_integrity", "unsupported_extractor", "extractor_mismatch",
                                         "wrong_snapshot", "extraction_integrity", "derivation_mismatch"})


def _check_extract_locator(where: str, item: EvidenceInput, snapshot: SourceSnapshot, raw: bytes,
                           extraction: SnapshotExtraction | None, layout: DataLayout) -> tuple[str, str]:
    """Validate an ``extract_quote`` locator (spec §10.3); the raw-evidence :func:`_check_locator` is unchanged and
    never used for it. Passes only when the extraction exists, belongs to the cited snapshot, is bound to its current
    raw hash, verifies against its record, re-derives byte for byte from the verified raw bytes, and contains the
    quote exactly. Returns ``(locator, excerpt_sha256)``."""
    if extraction is None:
        raise ResearchValidationError(f"{where}: the extraction does not exist")
    if extraction.snapshot_id != snapshot.id:
        raise ResearchValidationError(f"{where}: the extraction belongs to a different snapshot")
    data = read_extraction(layout, extraction)
    if data is None:
        raise ResearchConflictError(f"{where}: the cited extraction is missing; it failed its integrity check")
    try:
        verified = verify_extract_quote(
            raw=raw, raw_sha256=snapshot.sha256, raw_size_bytes=snapshot.size_bytes,
            raw_content_type=snapshot.content_type, extraction=data,
            record=ExtractionRecord(extractor=extraction.extractor, snapshot_sha256=extraction.snapshot_sha256,
                                    sha256=extraction.sha256, size_bytes=extraction.size_bytes),
            quote=item.locator)
    except ExtractedEvidenceError as exc:
        if exc.code in _EXTRACTION_INTEGRITY_CODES:
            raise ResearchConflictError(f"{where}: the cited extraction failed its integrity check ({exc.code})") \
                from None
        raise ResearchValidationError(f"{where}: {exc}") from None
    return verified.locator, verified.excerpt_sha256


class PackageService:
    def __init__(self, database: Database, layout: DataLayout, *, clock: Callable[[], datetime] = utc_now,
                 id_factory: Callable[[], str] = new_public_id) -> None:
        self.database = database
        self.layout = layout
        self.clock = clock
        self.id_factory = id_factory

    # ------------------------------------------------------------------ lookups

    @staticmethod
    def _project(session, project_public_id: str) -> Project:
        row = session.scalars(select(Project).where(Project.public_id == project_public_id)).first()
        if row is None:
            raise ResearchNotFoundError("project not found")
        return row

    @staticmethod
    def _package(session, package_public_id: str) -> tuple[ResearchPackage, Project]:
        found = session.execute(select(ResearchPackage, Project).join(Project, Project.id == ResearchPackage.project_id)
                                .where(ResearchPackage.public_id == package_public_id)).first()
        if found is None:
            raise ResearchNotFoundError("research package not found")
        return found[0], found[1]

    @staticmethod
    def version_row(session, version_public_id: str) -> tuple[ResearchPackageVersion, ResearchPackage, Project]:
        found = session.execute(
            select(ResearchPackageVersion, ResearchPackage, Project)
            .join(ResearchPackage, ResearchPackage.id == ResearchPackageVersion.package_id)
            .join(Project, Project.id == ResearchPackage.project_id)
            .where(ResearchPackageVersion.public_id == version_public_id)).first()
        if found is None:
            raise ResearchNotFoundError("research package version not found")
        return found[0], found[1], found[2]

    # ------------------------------------------------------------------ views

    def _claims(self, session, version: ResearchPackageVersion, package: ResearchPackage) -> list[ClaimView]:
        claims = list(session.scalars(select(Claim).where(Claim.package_version_id == version.id).order_by(Claim.ordinal)))
        views = []
        for claim in claims:
            rows = session.execute(
                select(ClaimEvidence, SourceSnapshot, Source, SnapshotExtraction.public_id)
                .join(SourceSnapshot, SourceSnapshot.id == ClaimEvidence.snapshot_id)
                .join(Source, Source.id == SourceSnapshot.source_id)
                .outerjoin(SnapshotExtraction, SnapshotExtraction.id == ClaimEvidence.extraction_id)
                .where(ClaimEvidence.claim_id == claim.id).order_by(ClaimEvidence.ordinal)).all()
            evidence = [EvidenceView(
                id=item.public_id, snapshot_id=snapshot.public_id, source_id=source.public_id,
                snapshot_sha256=item.snapshot_sha256, relation=item.relation, locator_type=item.locator_type,
                locator=item.locator, excerpt_sha256=item.excerpt_sha256,
                snapshot_is_latest=latest_snapshot_version(session, source.id) == snapshot.version,
                locator_verified=locator_verified(item.locator_type), extraction_id=extraction_public_id,
                extraction_sha256=item.extraction_sha256,
            ) for item, snapshot, source, extraction_public_id in rows]
            views.append(ClaimView(claim.public_id, claim.ordinal, claim.statement, claim.criticality,
                                   claim.disposition, evidence, version.public_id, package.public_id))
        return views

    def _summary(self, session, version: ResearchPackageVersion, package: ResearchPackage) -> VersionSummaryView:
        counts = session.execute(
            select(func.count(), func.sum((Claim.criticality == "critical") & (Claim.disposition == "unresolved")))
            .where(Claim.package_version_id == version.id)).one()
        return VersionSummaryView(
            id=version.public_id, package_id=package.public_id, version=version.version, topic=version.topic,
            content_sha256=version.content_sha256, claim_count=counts[0] or 0,
            unresolved_critical_count=int(counts[1] or 0), created_at=version.created_at,
            review=package_version_review(session, version, self.layout))

    def _full(self, session, version: ResearchPackageVersion, package: ResearchPackage) -> VersionView:
        return VersionView(**vars(self._summary(session, version, package)), summary=version.summary,
                           claims=self._claims(session, version, package),
                           approvals=[approval_view(row) for row in approvals_for(session, package_version_id=version.id)])

    def _package_view(self, session, package: ResearchPackage, project: Project) -> PackageView:
        latest = session.scalars(select(ResearchPackageVersion).where(ResearchPackageVersion.package_id == package.id)
                                 .order_by(ResearchPackageVersion.version.desc()).limit(1)).first()
        count = session.scalar(select(func.count()).select_from(ResearchPackageVersion)
                               .where(ResearchPackageVersion.package_id == package.id)) or 0
        return PackageView(package.public_id, project.public_id, package.title, package.created_at, count,
                           latest.public_id if latest else None)

    # ------------------------------------------------------------------ packages

    def create_package(self, project_public_id: str, *, title: str) -> PackageView:
        title = clean_text("title", title, required=True, maximum=300)  # type: ignore[assignment]
        reject_credentials({"title": title})
        with self.database.write() as session:
            project = self._project(session, project_public_id)
            if project.status != "active":
                raise ResearchConflictError("research packages cannot be created in an archived project")
            row = ResearchPackage(public_id=self.id_factory(), project_id=project.id, title=title,
                                  created_at=self.clock())
            session.add(row)
            session.flush()
            return self._package_view(session, row, project)

    def list_packages(self, project_public_id: str, *, limit: int = 50,
                      after: tuple[datetime, str] | None = None) -> tuple[list[PackageView], tuple[datetime, str] | None]:
        if not 1 <= limit <= 200:
            raise ResearchValidationError("limit must be between 1 and 200")
        with self.database.read() as session:
            project = self._project(session, project_public_id)
            query = (select(ResearchPackage).where(ResearchPackage.project_id == project.id)
                     .order_by(ResearchPackage.created_at.desc(), ResearchPackage.public_id.desc()).limit(limit + 1))
            if after is not None:
                query = query.where(or_(ResearchPackage.created_at < after[0],
                                        and_(ResearchPackage.created_at == after[0],
                                             ResearchPackage.public_id < after[1])))
            rows = list(session.scalars(query))
            more = len(rows) > limit
            rows = rows[:limit]
            return ([self._package_view(session, row, project) for row in rows],
                    (rows[-1].created_at, rows[-1].public_id) if more else None)

    def get_package(self, package_public_id: str) -> PackageDetailView:
        with self.database.read() as session:
            package, project = self._package(session, package_public_id)
            view = self._package_view(session, package, project)
            latest = None
            if view.latest_version_id:
                row = session.scalars(select(ResearchPackageVersion)
                                      .where(ResearchPackageVersion.public_id == view.latest_version_id)).one()
                latest = self._summary(session, row, package)
            return PackageDetailView(**vars(view), latest_version=latest)

    # ------------------------------------------------------------------ versions

    def create_version(self, package_public_id: str, *, topic: str, summary: str | None,
                       claims: list[ClaimInput]) -> VersionView:
        with self.database.write() as session:
            version, package = self.create_version_in(session, package_public_id, topic=topic, summary=summary,
                                                      claims=claims)
            return self._full(session, version, package)

    def create_version_in(self, session, package_public_id: str, *, topic: str, summary: str | None,
                          claims: list[ClaimInput], origin: str = "human",
                          created_by_stage_run_id: int | None = None) -> tuple[ResearchPackageVersion, ResearchPackage]:
        """Validate and insert one version in the caller's write transaction. The M3.1 Research stage calls this with
        ``origin = "agent"`` and its stage run, so the version and its ``workflow_stage_outputs`` row commit together
        (spec §3.2, §4). Every check of :meth:`create_version` applies unchanged."""
        if origin not in ("human", "agent") or (origin == "agent") != (created_by_stage_run_id is not None):
            raise ResearchValidationError("an agent version needs its stage run, and only an agent version has one")
        topic = clean_text("topic", topic, required=True, maximum=500)  # type: ignore[assignment]
        summary = clean_text("summary", summary, required=False, maximum=20000, multiline=True)
        reject_credentials({"topic": topic, "summary": summary})
        clean_claims = _validate_claims(claims)
        now = self.clock()
        package, project = self._package(session, package_public_id)
        if project.status != "active":
            raise ResearchConflictError("an archived project cannot record new package versions")
        # Resolve and verify every cited snapshot once: same project, intact file.
        cited: dict[str, tuple[SourceSnapshot, Source, bytes]] = {}
        for claim in clean_claims:
            for item in claim.evidence:
                if item.snapshot_id in cited:
                    continue
                found = session.execute(
                    select(SourceSnapshot, Source).join(Source, Source.id == SourceSnapshot.source_id)
                    .where(SourceSnapshot.public_id == item.snapshot_id)).first()
                if found is None or found[1].project_id != project.id:
                    raise ResearchValidationError("evidence cites a snapshot that does not exist in this project")
                try:
                    data = verified_bytes(self.layout, found[0])
                except SnapshotIntegrityError:
                    raise ResearchConflictError("evidence cites a snapshot that fails its integrity check") from None
                cited[item.snapshot_id] = (found[0], found[1], data)
        prepared = []
        for index, claim in enumerate(clean_claims, start=1):
            items = []
            for position, item in enumerate(claim.evidence, start=1):
                snapshot, _source, data = cited[item.snapshot_id]
                where = f"claims[{index}].evidence[{position}]"
                extraction = None
                if item.locator_type == "extract_quote":
                    extraction = session.scalars(select(SnapshotExtraction).where(
                        SnapshotExtraction.public_id == item.extraction_id)).first()
                    locator, excerpt = _check_extract_locator(where, item, snapshot, data, extraction,
                                                              self.layout)
                else:
                    locator, excerpt = _check_locator(where, item, snapshot, data)
                items.append((item, snapshot, locator, excerpt, extraction))
            prepared.append((claim, items))
        number = (session.scalar(select(func.max(ResearchPackageVersion.version))
                                 .where(ResearchPackageVersion.package_id == package.id)) or 0) + 1
        canonical = {
            "kind": "research_package_version", "package_id": package.public_id, "version": number,
            "topic": topic, "summary": summary,
            "claims": [{"ordinal": index, "statement": claim.statement, "criticality": claim.criticality,
                        "disposition": claim.disposition,
                        "evidence": [_canonical_evidence(item, snapshot, locator, excerpt, extraction)
                                     for item, snapshot, locator, excerpt, extraction in items]}
                       for index, (claim, items) in enumerate(prepared, start=1)],
        }
        version = ResearchPackageVersion(public_id=self.id_factory(), package_id=package.id, version=number,
                                         topic=topic, summary=summary, content_sha256=canonical_sha256(canonical),
                                         created_at=now, origin=origin,
                                         created_by_stage_run_id=created_by_stage_run_id)
        session.add(version)
        session.flush()
        for index, (claim, items) in enumerate(prepared, start=1):
            claim_row = Claim(public_id=self.id_factory(), package_version_id=version.id, ordinal=index,
                              statement=claim.statement, criticality=claim.criticality,
                              disposition=claim.disposition)
            session.add(claim_row)
            session.flush()
            for position, (item, snapshot, locator, excerpt, extraction) in enumerate(items, start=1):
                session.add(ClaimEvidence(public_id=self.id_factory(), claim_id=claim_row.id,
                                          snapshot_id=snapshot.id, ordinal=position, relation=item.relation,
                                          locator_type=item.locator_type, locator=locator,
                                          excerpt_sha256=excerpt, snapshot_sha256=snapshot.sha256,
                                          extraction_id=extraction.id if extraction is not None else None,
                                          extraction_sha256=extraction.sha256 if extraction is not None
                                          else None))
        session.flush()
        return version, package

    def list_versions(self, package_public_id: str, *, limit: int = 50,
                      before_version: int | None = None) -> tuple[list[VersionSummaryView], int | None]:
        """Newest first; ``before_version`` continues the page."""
        if not 1 <= limit <= 200:
            raise ResearchValidationError("limit must be between 1 and 200")
        with self.database.read() as session:
            package, _project = self._package(session, package_public_id)
            query = (select(ResearchPackageVersion).where(ResearchPackageVersion.package_id == package.id)
                     .order_by(ResearchPackageVersion.version.desc()).limit(limit + 1))
            if before_version is not None:
                query = query.where(ResearchPackageVersion.version < before_version)
            rows = list(session.scalars(query))
            more = len(rows) > limit
            rows = rows[:limit]
            return [self._summary(session, row, package) for row in rows], (rows[-1].version if more else None)

    def get_version(self, version_public_id: str) -> VersionView:
        with self.database.read() as session:
            version, package, _project = self.version_row(session, version_public_id)
            return self._full(session, version, package)

    def get_claim(self, claim_public_id: str) -> ClaimView:
        with self.database.read() as session:
            found = session.execute(
                select(Claim, ResearchPackageVersion, ResearchPackage)
                .join(ResearchPackageVersion, ResearchPackageVersion.id == Claim.package_version_id)
                .join(ResearchPackage, ResearchPackage.id == ResearchPackageVersion.package_id)
                .where(Claim.public_id == claim_public_id)).first()
            if found is None:
                raise ResearchNotFoundError("claim not found")
            claim, version, package = found
            return next(view for view in self._claims(session, version, package) if view.id == claim.public_id)

    # ------------------------------------------------------------------ decisions

    def decide(self, version_public_id: str, *, decision: str, expected_sha256: str, note: str | None) -> VersionView:
        """Record an approve/reject decision bound to the exact content hash (append-only)."""
        note = clean_text("note", note, required=False, maximum=1000, multiline=True)
        reject_credentials({"note": note})
        with self.database.write() as session:
            version, package, project = self.version_row(session, version_public_id)
            if project.status != "active":
                raise ResearchConflictError("decisions cannot be recorded in an archived project")
            if expected_sha256 != version.content_sha256:
                raise ResearchConflictError("expected_sha256 does not match this version's content_sha256")
            if decision == "approved":
                review = package_version_review(session, version, self.layout)
                if not review.is_latest:
                    raise ResearchConflictError("only the latest package version can be approved")
                if any(not reason.startswith("newer") for reason in review.stale_reasons):
                    raise ResearchConflictError("a stale package version cannot be approved: " +
                                                "; ".join(review.stale_reasons))
                blocking = session.scalar(select(func.count()).select_from(Claim).where(
                    Claim.package_version_id == version.id, Claim.criticality == "critical",
                    Claim.disposition == "unresolved")) or 0
                if blocking:
                    raise ResearchConflictError(f"{blocking} critical claim(s) are unresolved; resolve them in a new version")
            session.add(Approval(public_id=self.id_factory(), package_version_id=version.id, plan_version_id=None,
                                 decision=decision, target_sha256=version.content_sha256, reviewer=REVIEWER, note=note,
                                 decided_at=self.clock()))
            session.flush()
            return self._full(session, version, package)
