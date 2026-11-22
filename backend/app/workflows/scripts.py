"""Script versions and fact-check reports (M3.1 spec §3.4, §3.5, §12.1).

Both are immutable records. The ``persist_*`` functions run inside the caller's write transaction (the worker's
persist steps in M3.1-C/D) so that a record and its ``workflow_stage_outputs`` row commit together; they are
idempotent per ``(stage run, kind)``. :class:`ScriptService` exposes the read routes and a human script-version
creation used by tests and later batches. Script content is validated structurally here; the stage-specific format
limits (word and scene counts per profile) belong to the Scriptwriter's validate step (M3.1-D).
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from sqlalchemy import func, select

from app.db.engine import Database
from app.db.models import (
    FINDING_ASSESSMENTS, Claim, ContentPlan, ContentPlanVersion, FactCheckFinding, FactCheckReport, Project, Script,
    ScriptClaimRef, ScriptVersion, SnapshotExtraction, Source, SourceSnapshot, WorkflowStageOutput,
    WorkflowStageRun, utc_now,
)
from app.research.common import (
    ResearchConflictError, ResearchNotFoundError, ResearchValidationError, SnapshotIntegrityError, canonical_sha256,
    clean_text, new_public_id, reject_credentials,
)
from app.research.plans import plan_version_review
from app.research.sources import read_artifact
from app.runtime.atomic import atomic_create_bytes
from app.storage.paths import DataLayout
from app.workflows.extractions import verify_extraction
from app.workflows.state import script_version_review

NARRATION_WORDS_PER_MINUTE = 150
MAX_SCENES = 40
CITABLE_DISPOSITIONS = frozenset({"supported", "opinion"})


# --------------------------------------------------------------------------- views

@dataclass(frozen=True)
class SceneView:
    heading: str
    narration: str
    on_screen_text: str | None
    visual_intent: str
    claim_ids: list[str]


@dataclass(frozen=True)
class ScriptVersionView:
    id: str
    script_id: str
    version: int
    content_plan_version_id: str
    format: str
    content_sha256: str
    size_bytes: int
    word_count: int
    estimated_seconds: int
    origin: str
    created_by_stage_run_id: str | None
    created_at: datetime
    is_latest: bool
    stale_reasons: list[str]
    decision: str | None
    title_working: str | None = None
    scenes: list[SceneView] | None = None
    integrity: str | None = None  # verified | mismatch | missing (detail view only)


@dataclass(frozen=True)
class ScriptView:
    id: str
    project_id: str
    content_plan_id: str
    created_at: datetime
    version_count: int
    latest_version: ScriptVersionView | None


@dataclass(frozen=True)
class FindingView:
    id: str
    ordinal: int
    origin: str
    code: str | None
    scene: int | None
    sentence: str | None
    assessment: str | None
    claim_ids: list[str]
    quote: str | None
    snapshot_id: str | None
    extraction_id: str | None
    note: str | None
    blocking: bool


@dataclass(frozen=True)
class ReportView:
    id: str
    script_version_id: str
    kind: str
    script_sha256: str
    content_sha256: str
    stage_run_id: str
    blocking_count: int
    created_at: datetime
    #: Spec §9: invalid when its script version is stale or a cited snapshot is no longer latest.
    valid: bool
    invalid_reasons: list[str]
    findings: list[FindingView]


# --------------------------------------------------------------------------- inputs

@dataclass(frozen=True)
class FindingInput:
    code: str | None = None
    scene: int | None = None
    sentence: str | None = None
    assessment: str | None = None
    claim_ids: list[str] = field(default_factory=list)
    quote: str | None = None
    snapshot_id: str | None = None
    extraction_id: str | None = None
    note: str | None = None
    blocking: bool = False


def _scene_texts(content: dict) -> tuple[str | None, list[dict]]:
    if not isinstance(content, dict) or set(content) - {"title_working", "scenes"}:
        raise ResearchValidationError("script content must be {title_working, scenes}")
    title = content.get("title_working")
    if title is not None:
        title = clean_text("title_working", title, required=True, maximum=120)
    scenes = content.get("scenes")
    if not isinstance(scenes, list) or not 1 <= len(scenes) <= MAX_SCENES:
        raise ResearchValidationError(f"a script needs 1 to {MAX_SCENES} scenes")
    clean = []
    for index, scene in enumerate(scenes, start=1):
        where = f"scenes[{index}]"
        allowed = {"heading", "narration", "on_screen_text", "visual_intent", "claim_refs"}
        if not isinstance(scene, dict) or set(scene) - allowed:
            raise ResearchValidationError(f"{where} has unknown fields")
        refs = scene.get("claim_refs", [])
        if not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs) or len(refs) != len(set(refs)):
            raise ResearchValidationError(f"{where}.claim_refs must be a list of distinct claim IDs")
        item = {
            "heading": clean_text(f"{where}.heading", scene.get("heading"), required=True, maximum=120),
            "narration": clean_text(f"{where}.narration", scene.get("narration"), required=True, maximum=2000,
                                    multiline=True),
            "on_screen_text": clean_text(f"{where}.on_screen_text", scene.get("on_screen_text"), required=False,
                                         maximum=200),
            "visual_intent": clean_text(f"{where}.visual_intent", scene.get("visual_intent"), required=True,
                                        maximum=300),
            "claim_refs": refs,
        }
        reject_credentials({f"{where}.{key}": value for key, value in item.items() if isinstance(value, str)})
        clean.append(item)
    return title, clean


def script_path(project_public_id: str, script_public_id: str, version_public_id: str) -> str:
    return f"projects/{project_public_id}/scripts/{script_public_id}/versions/{version_public_id}.json"


def _register_output(session, stage_run: WorkflowStageRun | None, kind: str, public_id: str, sha256: str,
                     now: datetime, id_factory: Callable[[], str]) -> None:
    if stage_run is not None:
        session.add(WorkflowStageOutput(public_id=id_factory(), stage_run_id=stage_run.id, kind=kind,
                                        output_public_id=public_id, content_sha256=sha256, created_at=now))
        session.flush()


def persist_script_version(session, layout: DataLayout, written: list[Path], *, plan_version: ContentPlanVersion,
                           content: dict, stage_run: WorkflowStageRun | None, now: datetime,
                           id_factory: Callable[[], str] = new_public_id) -> ScriptVersion:
    """Insert a script version (and, for a stage run, its output row) in the caller's transaction."""
    if stage_run is not None:
        existing = session.scalars(select(ScriptVersion)
                                   .where(ScriptVersion.created_by_stage_run_id == stage_run.id)).first()
        if existing is not None:
            return existing  # idempotent persist step
    review = plan_version_review(session, plan_version, layout)
    if review.state != "approved":
        raise ResearchConflictError("a script needs an effectively approved content plan version")
    title, scenes = _scene_texts(content)
    claims = {claim.public_id: claim for claim in session.scalars(
        select(Claim).where(Claim.package_version_id == plan_version.package_version_id))}
    for index, scene in enumerate(scenes, start=1):
        for ref in scene["claim_refs"]:
            claim = claims.get(ref)
            if claim is None:
                raise ResearchValidationError(f"scenes[{index}] cites a claim outside the plan's package version")
            if claim.disposition not in CITABLE_DISPOSITIONS:
                raise ResearchValidationError(f"scenes[{index}] cites a claim that is {claim.disposition}")
    plan = session.get(ContentPlan, plan_version.plan_id)
    project = session.get(Project, plan.project_id)
    script = session.scalars(select(Script).where(Script.plan_id == plan.id).order_by(Script.id).limit(1)).first()
    if script is None:
        script = Script(public_id=id_factory(), project_id=project.id, plan_id=plan.id, created_at=now)
        session.add(script)
        session.flush()
    number = (session.scalar(select(func.max(ScriptVersion.version)).where(ScriptVersion.script_id == script.id))
              or 0) + 1
    public_id = id_factory()
    canonical = {"kind": "script_version", "script_id": script.public_id, "version": number,
                 "content_plan_version_id": plan_version.public_id, "format": plan_version.format,
                 "title_working": title, "scenes": scenes}
    data = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    words = sum(len(scene["narration"].split()) for scene in scenes)
    relative = script_path(project.public_id, script.public_id, public_id)
    row = ScriptVersion(public_id=public_id, script_id=script.id, version=number, plan_version_id=plan_version.id,
                        format=plan_version.format, content_sha256=canonical_sha256(canonical),
                        artifact_path=relative, size_bytes=len(data), word_count=words,
                        estimated_seconds=math.ceil(words * 60 / NARRATION_WORDS_PER_MINUTE),
                        origin="agent" if stage_run is not None else "human",
                        created_by_stage_run_id=stage_run.id if stage_run is not None else None, created_at=now)
    session.add(row)
    session.flush()
    for index, scene in enumerate(scenes, start=1):
        for ref in scene["claim_refs"]:
            session.add(ScriptClaimRef(public_id=id_factory(), script_version_id=row.id, scene=index,
                                       claim_id=claims[ref].id))
    session.flush()
    target = layout.resolve_inside(relative)
    atomic_create_bytes(target, data)
    written.append(target)
    if hashlib.sha256(target.read_bytes()).hexdigest() != hashlib.sha256(data).hexdigest():
        raise SnapshotIntegrityError("the script file did not verify after writing")
    _register_output(session, stage_run, "script_version", row.public_id, row.content_sha256, now, id_factory)
    return row


def persist_fact_check_report(session, layout: DataLayout, *, script_version: ScriptVersion, kind: str,
                              stage_run: WorkflowStageRun, findings: list[FindingInput], now: datetime,
                              id_factory: Callable[[], str] = new_public_id) -> FactCheckReport:
    """Insert one report, its findings and its output row in the caller's transaction (spec §3.5). Idempotent per
    ``(stage run, kind)``: an existing report is returned, never duplicated or updated."""
    if kind not in ("deterministic", "agent"):
        raise ResearchValidationError("kind must be deterministic or agent")
    existing = session.scalars(select(FactCheckReport).where(FactCheckReport.created_by_stage_run_id == stage_run.id,
                                                             FactCheckReport.kind == kind)).first()
    if existing is not None:
        return existing
    if stage_run.stage != "factcheck":
        raise ResearchValidationError("fact-check reports belong to a factcheck stage run")
    if kind == "agent" and session.scalars(select(FactCheckReport.id).where(
            FactCheckReport.created_by_stage_run_id == stage_run.id,
            FactCheckReport.kind == "deterministic")).first() is None:
        raise ResearchConflictError("the deterministic report must be persisted before the agent report")
    claims = {claim.public_id: claim.id for claim in session.scalars(select(Claim).join(
        ContentPlanVersion, ContentPlanVersion.package_version_id == Claim.package_version_id)
        .where(ContentPlanVersion.id == script_version.plan_version_id))}
    script = session.get(Script, script_version.script_id)
    if script is None:  # pragma: no cover - protected by the version's foreign key
        raise ResearchConflictError("the script version has no script")
    prepared = []
    for ordinal, finding in enumerate(findings, start=1):
        where = f"findings[{ordinal}]"
        if kind == "deterministic" and (not finding.code or finding.assessment is not None):
            raise ResearchValidationError(f"{where}: deterministic findings carry a code and no assessment")
        if kind == "agent" and (finding.assessment not in FINDING_ASSESSMENTS or finding.code is not None):
            raise ResearchValidationError(f"{where}: agent findings carry an assessment and no code")
        unknown = [ref for ref in finding.claim_ids if ref not in claims]
        if unknown:
            raise ResearchValidationError(f"{where} cites a claim outside the script's package version")
        snapshot_id = extraction_id = None
        snapshot = extraction = None
        if finding.snapshot_id is not None:
            snapshot = session.scalars(select(SourceSnapshot).where(
                SourceSnapshot.public_id == finding.snapshot_id)).first()
            if snapshot is None:
                raise ResearchValidationError(f"{where} cites an unknown snapshot")
            snapshot_id = snapshot.id
        if finding.extraction_id is not None:
            if snapshot is None:
                raise ResearchValidationError(f"{where}: extraction_id requires snapshot_id")
            extraction = session.scalars(select(SnapshotExtraction).where(
                SnapshotExtraction.public_id == finding.extraction_id)).first()
            if extraction is None:
                raise ResearchValidationError(f"{where} cites an unknown extraction")
            extraction_id = extraction.id
            if extraction.snapshot_id != snapshot.id:
                raise ResearchValidationError(f"{where}: the extraction belongs to a different snapshot")
            source = session.get(Source, snapshot.source_id)
            if source is None or source.project_id != script.project_id:
                raise ResearchValidationError(f"{where}: the cited snapshot and extraction must belong to the script project")
            try:
                integrity, data, _raw = verify_extraction(layout, extraction, snapshot)
            except Exception:
                raise ResearchConflictError(f"{where}: the cited extraction failed its integrity check") from None
            if not integrity.valid or data is None:
                raise ResearchConflictError(f"{where}: the cited extraction failed its integrity check")
            if finding.quote is not None:
                if not isinstance(finding.quote, str) or not 1 <= len(finding.quote) <= 2000:
                    raise ResearchValidationError(f"{where}.quote must be 1 to 2000 characters")
                reject_credentials({f"{where}.quote": finding.quote})
                if finding.quote not in data.decode("utf-8"):
                    raise ResearchValidationError(f"{where}.quote does not occur exactly in the verified extraction")
        prepared.append((finding, snapshot_id, extraction_id))
    canonical = {"kind": f"fact_check_report.{kind}", "script_version_id": script_version.public_id,
                 "script_sha256": script_version.content_sha256, "stage_run_id": stage_run.public_id,
                 "findings": [{"ordinal": ordinal, "code": finding.code, "scene": finding.scene,
                               "sentence": finding.sentence, "assessment": finding.assessment,
                               "claim_ids": list(finding.claim_ids), "quote": finding.quote,
                               "snapshot_id": finding.snapshot_id, "extraction_id": finding.extraction_id,
                               "note": finding.note, "blocking": bool(finding.blocking)}
                              for ordinal, (finding, _s, _e) in enumerate(prepared, start=1)]}
    report = FactCheckReport(public_id=id_factory(), script_version_id=script_version.id, kind=kind,
                             script_sha256=script_version.content_sha256, content_sha256=canonical_sha256(canonical),
                             created_by_stage_run_id=stage_run.id,
                             blocking_count=sum(1 for finding, _s, _e in prepared if finding.blocking),
                             created_at=now)
    session.add(report)
    session.flush()
    for ordinal, (finding, snapshot_id, extraction_id) in enumerate(prepared, start=1):
        session.add(FactCheckFinding(
            public_id=id_factory(), report_id=report.id, ordinal=ordinal, origin=kind, code=finding.code,
            scene=finding.scene, sentence=finding.sentence, assessment=finding.assessment,
            claim_refs_json=json.dumps(list(finding.claim_ids)), quote=finding.quote, snapshot_id=snapshot_id,
            extraction_id=extraction_id, note=finding.note, blocking=1 if finding.blocking else 0))
    session.flush()
    _register_output(session, stage_run, f"fact_check_report.{kind}", report.public_id, report.content_sha256, now,
                     id_factory)
    return report


# --------------------------------------------------------------------------- service (reads, human creation)

class ScriptService:
    def __init__(self, database: Database, layout: DataLayout, *, clock: Callable[[], datetime] = utc_now,
                 id_factory: Callable[[], str] = new_public_id) -> None:
        self.database = database
        self.layout = layout
        self.clock = clock
        self.id_factory = id_factory

    def _version_view(self, session, row: ScriptVersion, *, detail: bool = False) -> ScriptVersionView:
        script = session.get(Script, row.script_id)
        plan_version = session.get(ContentPlanVersion, row.plan_version_id)
        stage_run = session.get(WorkflowStageRun, row.created_by_stage_run_id) if row.created_by_stage_run_id else None
        review = script_version_review(session, row, self.layout)
        extra: dict = {}
        if detail:
            try:
                data = self.layout.resolve_inside(row.artifact_path).read_bytes()
            except FileNotFoundError:
                data = None
            if data is None:
                extra["integrity"] = "missing"
            elif len(data) != row.size_bytes or canonical_sha256(json.loads(data)) != row.content_sha256:
                extra["integrity"] = "mismatch"
            else:
                content = json.loads(data)
                extra.update(integrity="verified", title_working=content["title_working"], scenes=[
                    SceneView(scene["heading"], scene["narration"], scene["on_screen_text"], scene["visual_intent"],
                              scene["claim_refs"]) for scene in content["scenes"]])
        return ScriptVersionView(
            id=row.public_id, script_id=script.public_id, version=row.version,
            content_plan_version_id=plan_version.public_id, format=row.format, content_sha256=row.content_sha256,
            size_bytes=row.size_bytes, word_count=row.word_count, estimated_seconds=row.estimated_seconds,
            origin=row.origin, created_by_stage_run_id=stage_run.public_id if stage_run else None,
            created_at=row.created_at, is_latest=review.is_latest, stale_reasons=review.reasons,
            decision=review.last_decision, **extra)

    def create_version(self, plan_version_public_id: str, content: dict) -> ScriptVersionView:
        """A human-written script version for an effectively approved plan version."""
        written: list[Path] = []
        try:
            with self.database.write() as session:
                found = session.execute(select(ContentPlanVersion, Project)
                                        .join(ContentPlan, ContentPlan.id == ContentPlanVersion.plan_id)
                                        .join(Project, Project.id == ContentPlan.project_id)
                                        .where(ContentPlanVersion.public_id == plan_version_public_id)).first()
                if found is None:
                    raise ResearchNotFoundError("content plan version not found")
                if found[1].status != "active":
                    raise ResearchConflictError("an archived project cannot record script versions")
                row = persist_script_version(session, self.layout, written, plan_version=found[0], content=content,
                                             stage_run=None, now=self.clock(), id_factory=self.id_factory)
                return self._version_view(session, row)
        except BaseException:
            for path in written:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise

    def get_script(self, script_public_id: str) -> ScriptView:
        with self.database.read() as session:
            found = session.execute(select(Script, Project, ContentPlan)
                                    .join(Project, Project.id == Script.project_id)
                                    .join(ContentPlan, ContentPlan.id == Script.plan_id)
                                    .where(Script.public_id == script_public_id)).first()
            if found is None:
                raise ResearchNotFoundError("script not found")
            script, project, plan = found
            count = session.scalar(select(func.count()).select_from(ScriptVersion)
                                   .where(ScriptVersion.script_id == script.id)) or 0
            latest = session.scalars(select(ScriptVersion).where(ScriptVersion.script_id == script.id)
                                     .order_by(ScriptVersion.version.desc()).limit(1)).first()
            return ScriptView(script.public_id, project.public_id, plan.public_id, script.created_at, count,
                              self._version_view(session, latest) if latest else None)

    def get_version(self, version_public_id: str) -> ScriptVersionView:
        with self.database.read() as session:
            row = session.scalars(select(ScriptVersion).where(ScriptVersion.public_id == version_public_id)).first()
            if row is None:
                raise ResearchNotFoundError("script version not found")
            return self._version_view(session, row, detail=True)

    def get_report(self, report_public_id: str) -> ReportView:
        with self.database.read() as session:
            found = session.execute(select(FactCheckReport, ScriptVersion, WorkflowStageRun)
                                    .join(ScriptVersion, ScriptVersion.id == FactCheckReport.script_version_id)
                                    .join(WorkflowStageRun, WorkflowStageRun.id == FactCheckReport.created_by_stage_run_id)
                                    .where(FactCheckReport.public_id == report_public_id)).first()
            if found is None:
                raise ResearchNotFoundError("fact-check report not found")
            report, version, stage_run = found
            return report_view(session, report, version, stage_run, self.layout)


def report_view(session, report: FactCheckReport, version: ScriptVersion, stage_run: WorkflowStageRun,
                layout: DataLayout) -> ReportView:
    from app.research.sources import latest_snapshot_version

    reasons = list(script_version_review(session, version, layout).reasons)
    if report.script_sha256 != version.content_sha256:  # pragma: no cover - versions are immutable
        reasons.append("the report is not bound to the script's content hash")
    rows = list(session.scalars(select(FactCheckFinding).where(FactCheckFinding.report_id == report.id)
                                .order_by(FactCheckFinding.ordinal)))
    script = session.get(Script, version.script_id)
    claim_ids = set()
    findings = []
    for row in rows:
        ids = json.loads(row.claim_refs_json)
        claim_ids.update(ids)
        snapshot = session.get(SourceSnapshot, row.snapshot_id) if row.snapshot_id else None
        extraction = session.get(SnapshotExtraction, row.extraction_id) if row.extraction_id else None
        if row.snapshot_id is not None:
            prefix = f"finding {row.public_id}"
            if snapshot is None:
                reasons.append(f"{prefix} snapshot is missing")
            else:
                try:
                    raw = read_artifact(layout, snapshot)
                    raw_valid = (raw is not None and len(raw) == snapshot.size_bytes
                                 and hashlib.sha256(raw).hexdigest() == snapshot.sha256)
                except Exception:
                    raw_valid = False
                if not raw_valid:
                    reasons.append(f"{prefix} snapshot failed integrity")
        if snapshot is not None and latest_snapshot_version(session, snapshot.source_id) > snapshot.version:
            reasons.append(f"cited snapshot {snapshot.public_id} is no longer the latest capture of its source")
        if row.extraction_id is not None:
            prefix = f"finding {row.public_id}"
            if snapshot is None:
                reasons.append(f"{prefix} extraction has no cited snapshot")
            elif extraction is None:
                reasons.append(f"{prefix} extraction is missing")
            elif extraction.snapshot_id != snapshot.id:
                reasons.append(f"{prefix} extraction does not belong to its cited snapshot")
            else:
                source = session.get(Source, snapshot.source_id)
                if script is None or source is None or source.project_id != script.project_id:
                    reasons.append(f"{prefix} extraction is outside the script project")
                try:
                    integrity, data, _raw = verify_extraction(layout, extraction, snapshot)
                except Exception:
                    integrity, data = None, None
                if integrity is None or not integrity.valid or data is None:
                    reasons.append(f"{prefix} extraction failed integrity")
                elif row.quote is not None:
                    try:
                        reject_credentials({f"{prefix}.quote": row.quote})
                        quote_valid = 1 <= len(row.quote) <= 2000 and row.quote in data.decode("utf-8")
                    except (ResearchValidationError, UnicodeDecodeError):
                        quote_valid = False
                    if not quote_valid:
                        reasons.append(f"{prefix} quote does not match its verified extraction")
        findings.append(FindingView(row.public_id, row.ordinal, row.origin, row.code, row.scene, row.sentence,
                                    row.assessment, ids, row.quote, snapshot.public_id if snapshot else None,
                                    extraction.public_id if extraction else None, row.note, bool(row.blocking)))
    return ReportView(report.public_id, version.public_id, report.kind, report.script_sha256, report.content_sha256,
                      stage_run.public_id, report.blocking_count, report.created_at, not reasons, reasons, findings)


__all__ = ["FindingInput", "FindingView", "ReportView", "SceneView", "ScriptService", "ScriptVersionView",
           "ScriptView", "persist_fact_check_report", "persist_script_version", "report_view", "script_path"]
