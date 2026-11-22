"""Derived workflow state (M3.1 spec §1, §1.1, §9). Pure reads: nothing here writes, enqueues or repairs.

``derive_run_state(session, run)`` computes a run's state from facts only: the run row, its stage runs and their jobs,
the M3.0-B package and plan versions with their review state, script versions, fact-check reports and approvals.
Because nothing derived is stored, an upstream change (a newer capture of a cited source, a newer version, a
rejection) is reflected by the next read, which reports the run back at the earliest stage whose input is no longer
effectively approved, together with the reasons.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import func, select

from app.db.models import (
    Approval, ContentPlanVersion, FactCheckReport, Job, ResearchPackageVersion, ScriptVersion, WorkflowRun,
    WorkflowStageOutput, WorkflowStageRun,
)
from app.research.packages import package_version_review
from app.research.plans import plan_version_review
from app.storage.paths import DataLayout

STAGE_ORDER = ("research", "strategy", "script", "factcheck")
OUTPUT_KIND_RANK = {"research_package_version": 0, "content_plan_version": 0, "script_version": 0,
                    "fact_check_report.deterministic": 1, "fact_check_report.agent": 2}
#: Kinds a stage run must have produced to count as complete.
COMPLETE_OUTPUTS = {"research": {"research_package_version"}, "strategy": {"content_plan_version"},
                    "script": {"script_version"},
                    "factcheck": {"fact_check_report.deterministic", "fact_check_report.agent"}}
RUN_STATES = ("draft", "research_running", "awaiting_research_approval", "ready_for_strategy", "strategy_running",
              "awaiting_plan_approval", "ready_for_script", "script_running", "ready_for_factcheck",
              "factcheck_running", "awaiting_script_approval", "script_approved", "stage_failed", "abandoned")


def stage_run_status(job: Job) -> str:
    """Spec §1.1: the stage-run status is a function of the joined job row."""
    status = job.status
    if status in ("queued", "running"):
        return "running"
    if status == "interrupted":
        if job.retry_policy == "verify":
            return "needs_verification"
        return "running" if job.retry_policy == "resume" else "failed"
    if status in ("succeeded", "failed", "cancelled", "needs_verification"):
        return status
    raise ValueError(f"unknown job status {status!r}")  # a programming error, never silently mapped


def derived_error_category(stage_run: WorkflowStageRun, status: str) -> str | None:
    if stage_run.error_category is not None:
        return stage_run.error_category
    if status == "needs_verification":
        return "interrupted_needs_verification"
    if status == "cancelled":
        return "cancelled"
    if status == "failed":
        return "unknown"
    return None


def sort_outputs(rows: list[WorkflowStageOutput]) -> list[WorkflowStageOutput]:
    """Fixed rank order, never alphabetical; an unknown kind raises (spec §3.1)."""
    for row in rows:
        if row.kind not in OUTPUT_KIND_RANK:
            raise ValueError(f"unknown output kind {row.kind!r}")
    return sorted(rows, key=lambda row: (OUTPUT_KIND_RANK[row.kind], row.created_at, row.output_public_id))


@dataclass(frozen=True)
class RunState:
    state: str
    failed_stage: str | None = None
    error_category: str | None = None
    stale_reasons: list[str] = field(default_factory=list)
    next_allowed_stage: str | None = None
    warnings: list[str] = field(default_factory=list)


def _latest(session, model, column, value):
    return session.scalars(select(model).where(column == value).order_by(model.version.desc()).limit(1)).first()


def _chain_state(session, run: WorkflowRun, layout: DataLayout) -> RunState:
    """Where the run stands from its products and gates alone, ignoring in-flight or failed stage runs."""
    package_version = _latest(session, ResearchPackageVersion, ResearchPackageVersion.package_id,
                              run.research_package_id)
    if package_version is None:
        return RunState("draft", next_allowed_stage="research")
    review = package_version_review(session, package_version, layout)
    if review.state == "draft":
        return RunState("awaiting_research_approval")
    if review.state != "approved":  # rejected or stale: back to research
        reasons = review.stale_reasons or [f"research package version {package_version.public_id} was rejected"]
        return RunState("draft", stale_reasons=reasons, next_allowed_stage="research")

    plan_version = session.scalars(
        select(ContentPlanVersion).where(ContentPlanVersion.package_version_id == package_version.id)
        .order_by(ContentPlanVersion.created_at.desc(), ContentPlanVersion.id.desc()).limit(1)).first()
    if plan_version is None:
        return RunState("ready_for_strategy", next_allowed_stage="strategy")
    plan_review = plan_version_review(session, plan_version, layout)
    if plan_review.state == "draft":
        return RunState("awaiting_plan_approval")
    if plan_review.state != "approved":
        reasons = plan_review.stale_reasons or [f"content plan version {plan_version.public_id} was rejected"]
        return RunState("ready_for_strategy", stale_reasons=reasons, next_allowed_stage="strategy")

    script_version = session.scalars(
        select(ScriptVersion).where(ScriptVersion.plan_version_id == plan_version.id)
        .order_by(ScriptVersion.created_at.desc(), ScriptVersion.id.desc()).limit(1)).first()
    if script_version is None:
        return RunState("ready_for_script", next_allowed_stage="script")
    script_review = script_version_review(session, script_version, layout)
    if script_review.reasons:
        return RunState("ready_for_script", stale_reasons=script_review.reasons, next_allowed_stage="script")
    if script_review.last_decision == "rejected":
        return RunState("ready_for_script", stale_reasons=[f"script version {script_version.public_id} was rejected"],
                        next_allowed_stage="script")
    if script_review.last_decision == "approved":
        return RunState("script_approved")
    if complete_fact_check(session, script_version) is None:
        return RunState("ready_for_factcheck", next_allowed_stage="factcheck")
    return RunState("awaiting_script_approval")


@dataclass(frozen=True)
class ScriptReview:
    is_latest: bool
    reasons: list[str]
    last_decision: str | None


def script_version_review(session, version: ScriptVersion, layout: DataLayout) -> ScriptReview:
    """Spec §9: stale when its plan version is no longer effectively approved, or a newer script version exists."""
    latest = session.scalar(select(func.max(ScriptVersion.version))
                            .where(ScriptVersion.script_id == version.script_id)) or version.version
    reasons = [] if version.version == latest else ["newer script version exists"]
    plan_version = session.get(ContentPlanVersion, version.plan_version_id)
    plan_review = plan_version_review(session, plan_version, layout)
    if plan_review.state != "approved":
        reasons.append(f"content plan version {plan_version.public_id} is no longer approved ({plan_review.state})")
    last = session.scalars(select(Approval).where(Approval.script_version_id == version.id)
                           .order_by(Approval.decided_at.desc(), Approval.id.desc()).limit(1)).first()
    return ScriptReview(version.version == latest, reasons, last.decision if last else None)


def complete_fact_check(session, version: ScriptVersion) -> int | None:
    """The newest fact-check stage run with both reports for this exact script hash, or None."""
    rows = session.execute(
        select(FactCheckReport.created_by_stage_run_id, func.count())
        .where(FactCheckReport.script_version_id == version.id,
               FactCheckReport.script_sha256 == version.content_sha256)
        .group_by(FactCheckReport.created_by_stage_run_id)
        .order_by(FactCheckReport.created_by_stage_run_id.desc())).all()
    return next((stage_run_id for stage_run_id, count in rows if count == 2), None)


def derive_run_state(session, run: WorkflowRun, layout: DataLayout) -> RunState:
    if run.abandoned_at is not None:
        return RunState("abandoned")
    chain = _chain_state(session, run, layout)
    last = session.execute(
        select(WorkflowStageRun, Job).join(Job, Job.id == WorkflowStageRun.job_id)
        .where(WorkflowStageRun.run_id == run.id).order_by(WorkflowStageRun.id.desc()).limit(1)).first()
    if last is None:
        return chain
    stage_run, job = last
    status = stage_run_status(job)
    if status == "running":
        return RunState(f"{stage_run.stage}_running", stale_reasons=chain.stale_reasons)
    if status == "succeeded":
        return chain
    produced = set(session.scalars(select(WorkflowStageOutput.kind)
                                   .where(WorkflowStageOutput.stage_run_id == stage_run.id)))
    if COMPLETE_OUTPUTS[stage_run.stage] <= produced:
        # Spec §8: the record was persisted but the job did not finish cleanly; show the stage as produced.
        return RunState(chain.state, stale_reasons=chain.stale_reasons, next_allowed_stage=chain.next_allowed_stage,
                        warnings=[f"the {stage_run.stage} job did not finish cleanly ({status})"])
    # A failure is the run's state only while it is still where the chain stands; if upstream changed since, the
    # chain (earlier stage, with reasons) wins.
    if chain.next_allowed_stage is not None and \
            STAGE_ORDER.index(chain.next_allowed_stage) < STAGE_ORDER.index(stage_run.stage):
        return chain
    return RunState("stage_failed", failed_stage=stage_run.stage,
                    error_category=derived_error_category(stage_run, status), stale_reasons=chain.stale_reasons,
                    next_allowed_stage=stage_run.stage)


__all__ = ["COMPLETE_OUTPUTS", "OUTPUT_KIND_RANK", "RUN_STATES", "RunState", "STAGE_ORDER", "ScriptReview",
           "complete_fact_check", "derive_run_state", "derived_error_category", "script_version_review",
           "sort_outputs", "stage_run_status"]
