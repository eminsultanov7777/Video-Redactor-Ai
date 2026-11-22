"""The Research stage, ``ai.workflow.research`` (M3.1 spec §3.2, §10.1–§10.3).

Inputs are the run topic, the run's research package and 1–20 source snapshots of the run's project. Each snapshot
must be the latest capture of an active, non-restricted source, verify against its recorded hash and size, and have a
supported type. Text, Markdown and JSON are sent as the raw text, unchanged. HTML is sent as its ``html-text/1``
extraction (recorded through :class:`~app.workflows.extractions.ExtractionService` and verified before use). PDFs,
images and every other type are refused (``unsupported_source_type``). Nothing is fetched from a URL.

Source text is untrusted data: it is placed only in nonce-delimited user messages by the deterministic renderer
(:mod:`app.workflows.render`), never in the system prompt. The same render runs at stage start with the fixed
placeholder nonce (:func:`dry_render`), so an oversized request is refused before anything is queued or consumed.

The model output (``research.v1``) is parsed strictly. Each evidence quote is mapped to the text the model saw:

* raw text sources give a ``text_quote`` locator, checked by the unmodified M3.0-B ``_check_locator`` against the
  verified raw snapshot;
* HTML sources give an ``extract_quote`` locator, checked by ``verify_extract_quote`` against the verified extraction
  (raw integrity, artifact integrity, binding and byte-for-byte re-derivation). It is never a ``text_quote``.

Evidence that fails is dropped and recorded as an issue in ``output.json``. Persisted dispositions are capped at
``unresolved`` or ``opinion``; the model's proposal and rationale stay in the artifact as advice. The version is
created by ``PackageService`` with ``origin = "agent"`` and ``created_by_stage_run_id``, together with its
``workflow_stage_outputs`` row, in the persist transaction.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select

from app.db.engine import Database
from app.db.models import (
    Project, ResearchPackage, ResearchPackageVersion, SnapshotExtraction, Source, SourceSnapshot, WorkflowRun, utc_now,
)
from app.jobs.runtime import JobType
from app.jobs.states import RetryPolicy
from app.research.common import (
    ResearchConflictError, ResearchValidationError, SnapshotIntegrityError, clean_text, new_public_id,
    reject_credentials,
)
from app.research.packages import ClaimInput, EvidenceInput, PackageService, _check_locator
from app.research.sources import latest_snapshot_version, verified_bytes
from app.storage.paths import DataLayout, PathOutsideDataRootError
from app.workflows.agents.research.v1 import schema as research_v1
from app.workflows.agentspec import AgentSpec, AgentSpecRegistry, default_registry
from app.workflows.evidence import ExtractedEvidenceError, ExtractionRecord, verify_extract_quote
from app.workflows.extract_html import EXTRACTOR_ID, extract_html_text
from app.workflows.extractions import ExtractionService, verify_extraction
from app.workflows.render import (
    PromptInputTooLargeError, PromptRenderError, PromptSource, PromptTooManyMessagesError, RenderedPrompt, dry_run,
    new_nonce, render_prompt,
)
from app.workflows.stages import Persisted, StageFailed, StagePayload, StageResult, StageRunContext, StageServices, \
    run_stage

JOB_TYPE = "ai.workflow.research"
RAW_TEXT_TYPES = frozenset({"text/plain", "text/markdown", "application/json"})
EXTRACTED_TYPES = frozenset({"text/html"})
SUPPORTED_TYPES = RAW_TEXT_TYPES | EXTRACTED_TYPES
MAX_SOURCES = 20
INPUT_SCHEMA = "gta6-stage-input/1"
OUTPUT_SCHEMA = research_v1.SCHEMA_ID


# --------------------------------------------------------------------------- source resolution

class SourceProblem(Exception):
    """A source set problem. ``code`` is ``not_in_project``, ``not_latest``, ``restricted`` or
    ``unsupported_source_type``; the message names the snapshot's public ID only."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def resolve_sources(session, project_id: str, snapshot_ids: list[str]) -> list[tuple[SourceSnapshot, Source]]:
    """Each snapshot must belong to the project and be the latest capture of an active, non-restricted source of a
    supported type, in the request's order (labels ``S1…Sn`` follow that order)."""
    if not isinstance(snapshot_ids, list) or not 1 <= len(snapshot_ids) <= MAX_SOURCES \
            or len(set(snapshot_ids)) != len(snapshot_ids):
        raise SourceProblem("not_in_project", f"snapshot_ids must list 1 to {MAX_SOURCES} distinct snapshots")
    resolved = []
    for snapshot_id in snapshot_ids:
        found = session.execute(select(SourceSnapshot, Source).join(Source, Source.id == SourceSnapshot.source_id)
                                .where(SourceSnapshot.public_id == snapshot_id)).first()
        if found is None or found[1].project_id != project_id:
            raise SourceProblem("not_in_project", "a snapshot does not exist in this project")
        snapshot, source = found
        if source.status != "active" or latest_snapshot_version(session, source.id) != snapshot.version:
            raise SourceProblem("not_latest", f"snapshot {snapshot_id} is not the latest snapshot of an active source")
        if source.rights_status == "restricted":
            raise SourceProblem("restricted", f"snapshot {snapshot_id} belongs to a restricted source")
        if snapshot.content_type not in SUPPORTED_TYPES:
            raise SourceProblem("unsupported_source_type",
                                f"unsupported_source_type: snapshot {snapshot_id} is {snapshot.content_type}; only "
                                "text, Markdown, JSON and HTML sources are sent")
        resolved.append((snapshot, source))
    return resolved


@dataclass(frozen=True)
class SourceText:
    label: str
    snapshot: SourceSnapshot
    source: Source
    text: str
    extraction: SnapshotExtraction | None = None

    @property
    def extractor(self) -> str | None:
        return EXTRACTOR_ID if self.snapshot.content_type in EXTRACTED_TYPES else None


def _task_values(topic: str, sources: list[SourceText]) -> dict[str, str]:
    index = [{"source_ref": item.label, "content_type": item.snapshot.content_type, "extractor": item.extractor,
              "title": item.source.title, "publisher": item.source.publisher, "url": item.source.url,
              "source_category": item.source.source_category, "rights_status": item.source.rights_status}
             for item in sources]
    return {"topic": topic, "sources": json.dumps(index, ensure_ascii=False, indent=1)}


def _prompt_sources(sources: list[SourceText]) -> list[PromptSource]:
    return [PromptSource(label=item.label, text=item.text, content_type=item.snapshot.content_type,
                         title=item.source.title, snapshot_sha256=item.snapshot.sha256, extractor=item.extractor)
            for item in sources]


def render_category(error: PromptRenderError) -> str:
    if isinstance(error, PromptTooManyMessagesError):
        return "too_many_messages"
    if isinstance(error, PromptInputTooLargeError):
        return "input_too_large"
    return "input_invalid"


def dry_render(session, layout: DataLayout, *, project_id: str, topic: str, snapshot_ids: list[str],
               spec: AgentSpec) -> RenderedPrompt:
    """Stage-start sizing (spec §10.1 step 5), read-only: the real render of step 2 with the placeholder nonce.

    HTML text is derived in memory with the same pinned extractor that step 2 records, so the byte counts are
    identical. Raises :class:`SourceProblem`, ``SnapshotIntegrityError``, ``ExtractionError`` or a
    :class:`~app.workflows.render.PromptRenderError`; nothing is written."""
    items = []
    for index, (snapshot, source) in enumerate(resolve_sources(session, project_id, snapshot_ids), start=1):
        raw = verified_bytes(layout, snapshot)
        text = extract_html_text(raw).text if snapshot.content_type in EXTRACTED_TYPES else raw.decode("utf-8")
        items.append(SourceText(f"S{index}", snapshot, source, text))
    return dry_run(spec, _task_values(topic, items), _prompt_sources(items))


# --------------------------------------------------------------------------- the stage definition

def _problem_category(problem: SourceProblem) -> str:
    return {"unsupported_source_type": "unsupported_source_type", "not_in_project": "input_invalid"}.get(
        problem.code, "gate_no_longer_met")


def _check_sources(session, stage_run: StageRunContext) -> list[tuple[SourceSnapshot, Source]]:
    try:
        return resolve_sources(session, stage_run.project_id, stage_run.input_refs.get("snapshot_ids"))
    except SourceProblem as problem:
        raise StageFailed(_problem_category(problem)) from None


def _verified_sources(session, layout: DataLayout, stage_run: StageRunContext) -> list[SourceText]:
    items = []
    for index, (snapshot, source) in enumerate(_check_sources(session, stage_run), start=1):
        try:
            raw = verified_bytes(layout, snapshot)
        except SnapshotIntegrityError:
            raise StageFailed("evidence_integrity") from None
        extraction = None
        if snapshot.content_type in EXTRACTED_TYPES:
            extraction = session.scalars(select(SnapshotExtraction).where(
                SnapshotExtraction.snapshot_id == snapshot.id, SnapshotExtraction.extractor == EXTRACTOR_ID)).first()
            if extraction is None:
                raise StageFailed("evidence_integrity")
            try:
                integrity, data, _raw = verify_extraction(layout, extraction, snapshot)
            except (OSError, PathOutsideDataRootError):  # an unreadable artifact is an integrity failure
                raise StageFailed("evidence_integrity") from None
            if not integrity.valid or data is None:
                raise StageFailed("evidence_integrity")
            text = data.decode("utf-8")
        else:
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                raise StageFailed("input_invalid") from None
        items.append(SourceText(f"S{index}", snapshot, source, text, extraction))
    return items


class ResearchStage:
    stage = "research"
    output_kinds = ("research_package_version",)
    precheck = None

    def __init__(self, *, clock: Callable[[], datetime] = utc_now,
                 id_factory: Callable[[], str] = new_public_id) -> None:
        self.clock = clock
        self.id_factory = id_factory

    # step 1 ------------------------------------------------------------------
    def check_inputs(self, session, layout: DataLayout, stage_run: StageRunContext) -> None:
        _check_sources(session, stage_run)

    # step 2 ------------------------------------------------------------------
    def assemble(self, database: Database, layout: DataLayout, stage_run: StageRunContext, nonce: str) -> dict:
        with database.read() as session:
            html = [snapshot.public_id for snapshot, _source in _check_sources(session, stage_run)
                    if snapshot.content_type in EXTRACTED_TYPES]
        extractions = ExtractionService(database, layout, clock=self.clock, id_factory=self.id_factory)
        for snapshot_public_id in html:  # recorded once per snapshot and extractor, then reused (spec §10.2)
            try:
                extractions.extract(snapshot_public_id)
            except (ResearchConflictError, SnapshotIntegrityError, OSError, PathOutsideDataRootError):
                # Includes an existing extraction (or its raw snapshot) that cannot be read while it is re-verified,
                # and an artifact that cannot be written: no verified text exists, so the stage fails closed.
                raise StageFailed("evidence_integrity") from None
            except ResearchValidationError:
                raise StageFailed("input_invalid") from None
        with database.read() as session:
            items = _verified_sources(session, layout, stage_run)
        try:
            rendered = render_prompt(stage_run.spec, _task_values(stage_run.topic, items), _prompt_sources(items),
                                     nonce=nonce)
        except PromptRenderError as error:
            raise StageFailed(render_category(error)) from None
        return {
            "schema": INPUT_SCHEMA, "stage": self.stage, "stage_run_id": stage_run.stage_run_public_id,
            "workflow_run_id": stage_run.run_public_id, "agent_spec": stage_run.spec.ref,
            "model": {"provider_id": stage_run.model.provider_id, "model_id": stage_run.model.model_id},
            "nonce": rendered.nonce, "total_bytes": rendered.total_bytes, "limit_bytes": rendered.limit_bytes,
            "sources": [{"label": item.label, "snapshot_id": item.snapshot.public_id,
                         "source_id": item.source.public_id, "snapshot_sha256": item.snapshot.sha256,
                         "content_type": item.snapshot.content_type, "extractor": item.extractor,
                         "extraction_id": item.extraction.public_id if item.extraction else None,
                         "extraction_sha256": item.extraction.sha256 if item.extraction else None,
                         "characters": len(item.text)} for item in items],
            "chunks": [{"label": chunk.label, "part": chunk.part, "parts": chunk.parts, "char_start": chunk.char_start,
                        "char_end": chunk.char_end, "message_index": chunk.message_index}
                       for chunk in rendered.chunks],
            "messages": [{"role": message.role, "content": message.content} for message in rendered.messages],
        }

    # step 4 ------------------------------------------------------------------
    def validate(self, database: Database, layout: DataLayout, stage_run: StageRunContext, input_document: dict,
                 text: str) -> dict:
        bundle = {item["label"]: item for item in input_document["sources"]}
        try:
            output = research_v1.parse(text, frozenset(bundle))
        except research_v1.OutputInvalid as invalid:
            return {"schema": OUTPUT_SCHEMA, "valid": False,
                    "issues": [{"code": "schema", "problem": problem} for problem in invalid.problems]}
        problems = _text_problems(output)
        if problems:
            return {"schema": OUTPUT_SCHEMA, "valid": False, "issues": problems}

        with database.read() as session:
            texts = self._evidence_sources(session, layout, bundle)
        issues: list[dict] = []
        claims = []
        advice = []
        for index, claim in enumerate(output.claims, start=1):
            evidence = []
            for position, item in enumerate(claim.evidence, start=1):
                mapped, code = _map_evidence(f"claims[{index}].evidence[{position}]", item, bundle[item.source_ref],
                                             texts[item.source_ref])
                if mapped is None:
                    issues.append({"code": code, "claim": index, "evidence": position,
                                   "source_ref": item.source_ref})
                else:
                    evidence.append(mapped)
            # Spec §3.2 rule 4: the agent never sets ``supported`` or ``contradicted``; a human does.
            disposition = "opinion" if claim.proposed_disposition == "opinion" else "unresolved"
            if disposition != claim.proposed_disposition:
                issues.append({"code": "disposition_capped", "claim": index,
                               "proposed_disposition": claim.proposed_disposition, "persisted": disposition})
            claims.append({"statement": claim.statement, "criticality": claim.criticality,
                           "disposition": disposition, "evidence": evidence})
            advice.append({"claim": index, "proposed_disposition": claim.proposed_disposition,
                           "rationale": claim.rationale})
        return {"schema": OUTPUT_SCHEMA, "valid": True, "issues": issues,
                "package_version": {"topic": stage_run.topic, "summary": output.summary, "claims": claims},
                "advice": advice, "gaps": list(output.gaps)}

    @staticmethod
    def _evidence_sources(session, layout: DataLayout, bundle: dict) -> dict:
        """The verified bytes the model saw, per label; they must still be the exact bytes recorded in input.json."""
        texts = {}
        for label, item in bundle.items():
            snapshot = session.scalars(select(SourceSnapshot)
                                       .where(SourceSnapshot.public_id == item["snapshot_id"])).first()
            if snapshot is None or snapshot.sha256 != item["snapshot_sha256"]:
                raise StageFailed("evidence_integrity")
            try:
                raw = verified_bytes(layout, snapshot)
            except SnapshotIntegrityError:
                raise StageFailed("evidence_integrity") from None
            extraction = None
            if item["extractor"] is not None:
                extraction = session.scalars(select(SnapshotExtraction).where(
                    SnapshotExtraction.public_id == item["extraction_id"])).first()
                if extraction is None or extraction.snapshot_id != snapshot.id \
                        or extraction.sha256 != item["extraction_sha256"]:
                    raise StageFailed("evidence_integrity")
            texts[label] = (snapshot, raw, extraction, layout)
        return texts

    # step 5 ------------------------------------------------------------------
    def persist(self, session, layout: DataLayout, stage_run: StageRunContext, output_document: dict,
                now: datetime) -> list[Persisted]:
        existing = session.scalars(select(ResearchPackageVersion).where(
            ResearchPackageVersion.created_by_stage_run_id == stage_run.stage_run_id)).first()
        if existing is not None:
            return [Persisted("research_package_version", existing.public_id, existing.content_sha256)]
        run = session.get(WorkflowRun, stage_run.run_id)
        project = session.get(Project, stage_run.project_id)
        if run.abandoned_at is not None or project.status != "active":
            raise StageFailed("gate_no_longer_met")
        try:
            resolve_sources(session, stage_run.project_id, stage_run.input_refs.get("snapshot_ids"))
        except SourceProblem:
            raise StageFailed("gate_no_longer_met") from None
        package = session.get(ResearchPackage, stage_run.package_id)
        version_input = output_document["package_version"]
        claims = [ClaimInput(statement=claim["statement"], criticality=claim["criticality"],
                             disposition=claim["disposition"],
                             evidence=[EvidenceInput(snapshot_id=item["snapshot_id"], relation=item["relation"],
                                                     locator_type=item["locator_type"], locator=item["locator"],
                                                     extraction_id=item["extraction_id"])
                                       for item in claim["evidence"]])
                  for claim in version_input["claims"]]
        if any(claim.disposition not in ("unresolved", "opinion") for claim in claims):
            raise StageFailed("invalid_output")  # defence in depth: never persist an agent verdict
        service = PackageService(None, layout, clock=lambda: now, id_factory=self.id_factory)  # type: ignore[arg-type]
        try:
            version, _package = service.create_version_in(
                session, package.public_id, topic=version_input["topic"], summary=version_input["summary"],
                claims=claims, origin="agent", created_by_stage_run_id=stage_run.stage_run_id)
        except (ResearchConflictError, ResearchValidationError, SnapshotIntegrityError, OSError,
                PathOutsideDataRootError):
            # An artifact that cannot be read at persist time fails closed: the transaction rolls back, so neither
            # the version nor its output row is written.
            raise StageFailed("evidence_integrity") from None
        return [Persisted("research_package_version", version.public_id, version.content_sha256)]


def _text_problems(output: research_v1.ResearchOutput) -> list[dict]:
    """Free text that would be persisted or kept must be clean and credential-free (codes and locations only)."""
    fields: list[tuple[str, str, int]] = [("summary", output.summary, research_v1.MAX_SUMMARY)]
    for index, claim in enumerate(output.claims, start=1):
        fields.append((f"claims[{index}].statement", claim.statement, research_v1.MAX_STATEMENT))
        if claim.rationale:
            fields.append((f"claims[{index}].rationale", claim.rationale, research_v1.MAX_RATIONALE))
    for index, gap in enumerate(output.gaps, start=1):
        fields.append((f"gaps[{index}]", gap, research_v1.MAX_GAP))
    problems = []
    for where, value, maximum in fields:
        try:
            clean_text(where, value, required=True, maximum=maximum, multiline=True)
            reject_credentials({where: value})
        except ResearchValidationError:
            problems.append({"code": "text_invalid", "field": where})
    return problems


def _map_evidence(where: str, item: research_v1.Evidence, source: dict, verified: tuple) -> tuple[dict | None, str]:
    snapshot, raw, extraction, layout = verified
    if source["extractor"] is None:
        # Raw text: the model saw the raw text, so the quote is a ``text_quote`` checked by the M3.0-B rule.
        evidence = EvidenceInput(snapshot_id=snapshot.public_id, relation=item.relation, locator_type="text_quote",
                                 locator=item.quote)
        try:
            locator, _excerpt = _check_locator(where, evidence, snapshot, raw)
        except ResearchValidationError:
            return None, "quote_not_verified"
        return {"snapshot_id": snapshot.public_id, "relation": item.relation, "locator_type": "text_quote",
                "locator": locator, "extraction_id": None}, ""
    # HTML: the model saw the extraction, so the quote is an ``extract_quote`` against that exact record.
    if extraction is None:
        raise StageFailed("evidence_integrity")
    try:
        data = layout.resolve_inside(extraction.artifact_path).read_bytes()
    except (OSError, PathOutsideDataRootError):
        raise StageFailed("evidence_integrity") from None
    try:
        verified_quote = verify_extract_quote(
            raw=raw, raw_sha256=snapshot.sha256, raw_size_bytes=snapshot.size_bytes,
            raw_content_type=snapshot.content_type, extraction=data,
            record=ExtractionRecord(extractor=extraction.extractor, snapshot_sha256=extraction.snapshot_sha256,
                                    sha256=extraction.sha256, size_bytes=extraction.size_bytes),
            quote=item.quote, expected_extractor=EXTRACTOR_ID)
    except ExtractedEvidenceError as exc:
        if exc.code in ("quote_missing", "quote_invalid"):
            return None, exc.code
        raise StageFailed("evidence_integrity") from None
    return {"snapshot_id": snapshot.public_id, "relation": item.relation, "locator_type": "extract_quote",
            "locator": verified_quote.locator, "extraction_id": extraction.public_id}, ""


def research_job_type(*, enabled: bool, agent_specs: Callable[[], AgentSpecRegistry] = default_registry,
                      clock: Callable[[], datetime] = utc_now, nonce: Callable[[], str] = new_nonce,
                      id_factory: Callable[[], str] = new_public_id) -> JobType:
    """The ``ai.workflow.research`` job type: light, ``RetryPolicy.VERIFY``, one attempt, not user-startable."""
    services = StageServices(enabled=enabled, agent_specs=agent_specs, clock=clock, new_nonce=nonce)
    definition = ResearchStage(clock=clock, id_factory=id_factory)

    async def handler(ctx) -> StageResult:
        return await run_stage(ctx, definition, services, id_factory)

    return JobType(JOB_TYPE, handler, RetryPolicy.VERIFY, payload_model=StagePayload, result_model=StageResult,
                   heavy=False, user_startable=False, max_attempts=1,
                   description="AI workflow: research package draft from the selected sources (one model call).")


__all__ = ["EXTRACTED_TYPES", "JOB_TYPE", "RAW_TEXT_TYPES", "ResearchStage", "SUPPORTED_TYPES",
           "SourceProblem", "dry_render", "render_category", "research_job_type", "resolve_sources"]
