"""Content plans built on approved research package versions (M3.0-B; blueprint §8, §9, §10).

A plan version is immutable and references exactly one package version. It can only be created while that
package version is effectively approved (approved, latest, not stale). It is stale whenever that package
version stops being effectively approved, or when a newer plan version exists. Approvals are append-only and
bound to ``content_sha256``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import and_, func, or_, select

from app.db.engine import Database
from app.db.models import (
    PROJECT_FORMATS, Approval, ContentPlan, ContentPlanVersion, Project, ResearchPackageVersion, utc_now,
)
from app.research.common import (
    ResearchConflictError, ResearchNotFoundError, ResearchValidationError, canonical_sha256, clean_text,
    new_public_id, reject_credentials,
)
from app.storage.paths import DataLayout
from app.research.packages import (
    REVIEWER, ApprovalView, PackageService, ReviewView, approval_view, approvals_for, package_version_review,
    resolve_state,
)


@dataclass(frozen=True)
class PlanVersionView:
    id: str
    plan_id: str
    version: int
    research_package_version_id: str
    format: str
    angle: str
    hook: str | None
    audience_promise: str | None
    outline: str
    content_sha256: str
    created_at: datetime
    review: ReviewView
    approvals: list[ApprovalView]


@dataclass(frozen=True)
class PlanView:
    id: str
    project_id: str
    title: str
    created_at: datetime
    version_count: int
    latest_version_id: str | None


@dataclass(frozen=True)
class PlanDetailView(PlanView):
    latest_version: PlanVersionView | None


def plan_version_review(session, version: ContentPlanVersion, layout: DataLayout) -> ReviewView:
    latest = session.scalar(select(func.max(ContentPlanVersion.version))
                            .where(ContentPlanVersion.plan_id == version.plan_id)) or version.version
    is_latest = version.version == latest
    reasons: list[str] = [] if is_latest else ["newer plan version exists"]
    package_version = session.get(ResearchPackageVersion, version.package_version_id)
    package_review = package_version_review(session, package_version, layout)
    if package_review.state != "approved":
        reasons.append(f"research package version {package_version.public_id} is no longer approved "
                       f"({package_review.state})")
    history = approvals_for(session, plan_version_id=version.id)
    last = history[-1] if history else None
    return ReviewView(resolve_state(last, reasons), is_latest, last.decided_at if last else None, reasons)


class PlanService:
    def __init__(self, database: Database, layout: DataLayout, *, clock: Callable[[], datetime] = utc_now,
                 id_factory: Callable[[], str] = new_public_id) -> None:
        self.database = database
        self.layout = layout
        self.clock = clock
        self.id_factory = id_factory

    @staticmethod
    def _plan(session, plan_public_id: str) -> tuple[ContentPlan, Project]:
        found = session.execute(select(ContentPlan, Project).join(Project, Project.id == ContentPlan.project_id)
                                .where(ContentPlan.public_id == plan_public_id)).first()
        if found is None:
            raise ResearchNotFoundError("content plan not found")
        return found[0], found[1]

    @staticmethod
    def _version(session, version_public_id: str) -> tuple[ContentPlanVersion, ContentPlan, Project]:
        found = session.execute(
            select(ContentPlanVersion, ContentPlan, Project)
            .join(ContentPlan, ContentPlan.id == ContentPlanVersion.plan_id)
            .join(Project, Project.id == ContentPlan.project_id)
            .where(ContentPlanVersion.public_id == version_public_id)).first()
        if found is None:
            raise ResearchNotFoundError("content plan version not found")
        return found[0], found[1], found[2]

    def _view(self, session, version: ContentPlanVersion, plan: ContentPlan) -> PlanVersionView:
        package_version = session.get(ResearchPackageVersion, version.package_version_id)
        return PlanVersionView(
            id=version.public_id, plan_id=plan.public_id, version=version.version,
            research_package_version_id=package_version.public_id, format=version.format, angle=version.angle,
            hook=version.hook, audience_promise=version.audience_promise, outline=version.outline,
            content_sha256=version.content_sha256, created_at=version.created_at,
            review=plan_version_review(session, version, self.layout),
            approvals=[approval_view(row) for row in approvals_for(session, plan_version_id=version.id)])

    def _plan_view(self, session, plan: ContentPlan, project: Project) -> PlanView:
        latest = session.scalars(select(ContentPlanVersion).where(ContentPlanVersion.plan_id == plan.id)
                                 .order_by(ContentPlanVersion.version.desc()).limit(1)).first()
        count = session.scalar(select(func.count()).select_from(ContentPlanVersion)
                               .where(ContentPlanVersion.plan_id == plan.id)) or 0
        return PlanView(plan.public_id, project.public_id, plan.title, plan.created_at, count,
                        latest.public_id if latest else None)

    # ------------------------------------------------------------------ plans

    def create_plan(self, project_public_id: str, *, title: str) -> PlanView:
        title = clean_text("title", title, required=True, maximum=300)  # type: ignore[assignment]
        reject_credentials({"title": title})
        with self.database.write() as session:
            project = session.scalars(select(Project).where(Project.public_id == project_public_id)).first()
            if project is None:
                raise ResearchNotFoundError("project not found")
            if project.status != "active":
                raise ResearchConflictError("content plans cannot be created in an archived project")
            row = ContentPlan(public_id=self.id_factory(), project_id=project.id, title=title, created_at=self.clock())
            session.add(row)
            session.flush()
            return self._plan_view(session, row, project)

    def list_plans(self, project_public_id: str, *, limit: int = 50,
                   after: tuple[datetime, str] | None = None) -> tuple[list[PlanView], tuple[datetime, str] | None]:
        if not 1 <= limit <= 200:
            raise ResearchValidationError("limit must be between 1 and 200")
        with self.database.read() as session:
            project = session.scalars(select(Project).where(Project.public_id == project_public_id)).first()
            if project is None:
                raise ResearchNotFoundError("project not found")
            query = (select(ContentPlan).where(ContentPlan.project_id == project.id)
                     .order_by(ContentPlan.created_at.desc(), ContentPlan.public_id.desc()).limit(limit + 1))
            if after is not None:
                query = query.where(or_(ContentPlan.created_at < after[0],
                                        and_(ContentPlan.created_at == after[0], ContentPlan.public_id < after[1])))
            rows = list(session.scalars(query))
            more = len(rows) > limit
            rows = rows[:limit]
            return ([self._plan_view(session, row, project) for row in rows],
                    (rows[-1].created_at, rows[-1].public_id) if more else None)

    def get_plan(self, plan_public_id: str) -> PlanDetailView:
        with self.database.read() as session:
            plan, project = self._plan(session, plan_public_id)
            view = self._plan_view(session, plan, project)
            latest = None
            if view.latest_version_id:
                row = session.scalars(select(ContentPlanVersion)
                                      .where(ContentPlanVersion.public_id == view.latest_version_id)).one()
                latest = self._view(session, row, plan)
            return PlanDetailView(**vars(view), latest_version=latest)

    # ------------------------------------------------------------------ versions

    def create_version(self, plan_public_id: str, *, research_package_version_id: str, format: str, angle: str,
                       hook: str | None, audience_promise: str | None, outline: str) -> PlanVersionView:
        if format not in PROJECT_FORMATS:
            raise ResearchValidationError("format must be short or long_form")
        angle = clean_text("angle", angle, required=True, maximum=500, multiline=True)  # type: ignore[assignment]
        hook = clean_text("hook", hook, required=False, maximum=500, multiline=True)
        audience_promise = clean_text("audience_promise", audience_promise, required=False, maximum=500, multiline=True)
        outline = clean_text("outline", outline, required=True, maximum=20000, multiline=True)  # type: ignore[assignment]
        reject_credentials({"angle": angle, "hook": hook, "audience_promise": audience_promise, "outline": outline})
        with self.database.write() as session:
            plan, project = self._plan(session, plan_public_id)
            if project.status != "active":
                raise ResearchConflictError("an archived project cannot record new plan versions")
            package_version, _package, package_project = PackageService.version_row(session, research_package_version_id)
            if package_project.id != project.id:
                raise ResearchValidationError("research_package_version_id belongs to another project")
            package_review = package_version_review(session, package_version, self.layout)
            if package_review.state != "approved":
                raise ResearchConflictError(
                    f"a content plan needs an approved, current research package version (it is {package_review.state})")
            number = (session.scalar(select(func.max(ContentPlanVersion.version))
                                     .where(ContentPlanVersion.plan_id == plan.id)) or 0) + 1
            canonical = {"kind": "content_plan_version", "plan_id": plan.public_id, "version": number,
                         "research_package_version_id": package_version.public_id,
                         "research_package_version_sha256": package_version.content_sha256, "format": format,
                         "angle": angle, "hook": hook, "audience_promise": audience_promise, "outline": outline}
            row = ContentPlanVersion(public_id=self.id_factory(), plan_id=plan.id, version=number,
                                     package_version_id=package_version.id, format=format, angle=angle, hook=hook,
                                     audience_promise=audience_promise, outline=outline,
                                     content_sha256=canonical_sha256(canonical), created_at=self.clock())
            session.add(row)
            session.flush()
            return self._view(session, row, plan)

    def list_versions(self, plan_public_id: str, *, limit: int = 50,
                      before_version: int | None = None) -> tuple[list[PlanVersionView], int | None]:
        if not 1 <= limit <= 200:
            raise ResearchValidationError("limit must be between 1 and 200")
        with self.database.read() as session:
            plan, _project = self._plan(session, plan_public_id)
            query = (select(ContentPlanVersion).where(ContentPlanVersion.plan_id == plan.id)
                     .order_by(ContentPlanVersion.version.desc()).limit(limit + 1))
            if before_version is not None:
                query = query.where(ContentPlanVersion.version < before_version)
            rows = list(session.scalars(query))
            more = len(rows) > limit
            rows = rows[:limit]
            return [self._view(session, row, plan) for row in rows], (rows[-1].version if more else None)

    def get_version(self, version_public_id: str) -> PlanVersionView:
        with self.database.read() as session:
            version, plan, _project = self._version(session, version_public_id)
            return self._view(session, version, plan)

    def decide(self, version_public_id: str, *, decision: str, expected_sha256: str, note: str | None) -> PlanVersionView:
        note = clean_text("note", note, required=False, maximum=1000, multiline=True)
        reject_credentials({"note": note})
        with self.database.write() as session:
            version, plan, project = self._version(session, version_public_id)
            if project.status != "active":
                raise ResearchConflictError("decisions cannot be recorded in an archived project")
            if expected_sha256 != version.content_sha256:
                raise ResearchConflictError("expected_sha256 does not match this version's content_sha256")
            if decision == "approved":
                review = plan_version_review(session, version, self.layout)
                if review.stale_reasons:
                    raise ResearchConflictError("this plan version cannot be approved: " + "; ".join(review.stale_reasons))
            session.add(Approval(public_id=self.id_factory(), package_version_id=None, plan_version_id=version.id,
                                 decision=decision, target_sha256=version.content_sha256, reviewer=REVIEWER, note=note,
                                 decided_at=self.clock()))
            session.flush()
            return self._view(session, version, plan)
