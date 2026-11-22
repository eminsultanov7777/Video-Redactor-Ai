"""Shared builders for the M3.1-A workflow tests (no network, no provider, no credentials)."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.db.engine import Database
from app.db.models import AIModel, AIProvider, Job, WorkflowStageRun
from app.db.schema import ensure_database
from app.jobs.queue import JobQueue
from app.projects.service import ProjectService
from app.research.packages import ClaimInput, EvidenceInput, PackageService
from app.research.plans import PlanService
from app.research.sources import SnapshotInput, SourceInput, SourceService
from app.storage.paths import DataLayout
from app.workflows.cloud import ACKNOWLEDGEMENT_VERSION, CloudProcessingService

T0 = datetime(2026, 11, 22, 12, 0, tzinfo=timezone.utc)
TEXT = "Rockstar confirmed alligators in Leonida.\nSecond line."
MODEL_ID = "gemini:gemini-test"


class Clock:
    def __init__(self, start: datetime = T0) -> None:
        self.now = start

    def __call__(self) -> datetime:
        self.now += timedelta(milliseconds=1)
        return self.now


@dataclass
class World:
    database: Database
    layout: DataLayout
    clock: Clock
    project_id: str = ""
    source_id: str = ""
    snapshot_id: str = ""
    extras: dict = field(default_factory=dict)

    # services ---------------------------------------------------------------
    def projects(self) -> ProjectService:
        return ProjectService(self.database, clock=self.clock)

    def sources(self) -> SourceService:
        return SourceService(self.database, self.layout, clock=self.clock)

    def packages(self) -> PackageService:
        return PackageService(self.database, self.layout, clock=self.clock)

    def plans(self) -> PlanService:
        return PlanService(self.database, self.layout, clock=self.clock)

    def cloud(self) -> CloudProcessingService:
        return CloudProcessingService(self.database, clock=self.clock)

    def queue(self) -> JobQueue:
        return JobQueue(self.database, clock=self.clock)

    def raw(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database.path)
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    # builders ---------------------------------------------------------------
    def project_version(self) -> int:
        return self.projects().get(self.project_id).version

    def enable_cloud(self) -> None:
        self.cloud().enable(self.project_id, expected_version=self.project_version(),
                            acknowledgement_version=ACKNOWLEDGEMENT_VERSION)

    def add_model(self, *, availability: str = "available", enabled: int = 1, provider: str = "gemini",
                  model_id: str = MODEL_ID) -> str:
        with self.database.write() as session:
            if session.get(AIProvider, provider) is None:
                session.add(AIProvider(id=provider, enabled=1, config_json="{}", created_at=T0, updated_at=T0))
                session.flush()
            session.add(AIModel(id=model_id, provider_id=provider, provider_model_id=model_id.split(":")[-1],
                                display_name="Test", enabled=enabled, availability=availability,
                                capabilities_json="[]", metadata_source="curated"))
        return model_id

    def capture(self, text: str = TEXT, *, content_type: str = "text/plain", source_id: str | None = None) -> str:
        result = self.sources().capture(source_id or self.source_id,
                                        SnapshotInput(content_type=content_type, text=text))
        return result.snapshot.id

    def package_version(self, package_id: str, *, disposition: str = "supported", criticality: str = "high") -> dict:
        evidence = [EvidenceInput(self.snapshot_id, "supports", "text_quote", "alligators in Leonida")] \
            if disposition == "supported" else []
        view = self.packages().create_version(package_id, topic="Trailer facts", summary=None, claims=[
            ClaimInput("Trailer 2 shows alligators", criticality, disposition, evidence)])
        return {"id": view.id, "sha": view.content_sha256, "claims": [claim.id for claim in view.claims]}

    def approve_package(self, version: dict) -> None:
        self.packages().decide(version["id"], decision="approved", expected_sha256=version["sha"], note=None)

    def plan_version(self, package_version_id: str, *, plan_id: str | None = None) -> dict:
        plans = self.plans()
        plan_id = plan_id or plans.create_plan(self.project_id, title="Plan").id
        view = plans.create_version(plan_id, research_package_version_id=package_version_id, format="short",
                                    angle="Angle", hook=None, audience_promise=None, outline="1. Intro")
        return {"id": view.id, "sha": view.content_sha256, "plan_id": plan_id}

    def approve_plan(self, version: dict) -> None:
        self.plans().decide(version["id"], decision="approved", expected_sha256=version["sha"], note=None)


def make_world(layout: DataLayout) -> World:
    ensure_database(layout.database_path)
    world = World(Database(layout.database_path), layout, Clock())
    world.project_id = world.projects().create(name="Vice City").id
    admitted = world.sources().admit(world.project_id, SourceInput(
        kind="text", title="Newswire", source_category="official", rights_status="public_reference"),
        SnapshotInput(content_type="text/plain", text=TEXT))
    world.source_id = admitted.source.id
    world.snapshot_id = admitted.snapshot.id
    return world


def insert_stage_run(world: World, run_public_id: str, *, stage: str = "research", job_status: str = "queued",
                     error_category: str | None = None, authorization_status: str = "consumed",
                     retry_policy: str = "verify") -> tuple[str, str, int]:
    """A stage run with its job and authorization inserted directly (the worker does this in M3.1-C)."""
    import uuid

    from app.db.models import AIRunAuthorization, WorkflowRun
    from sqlalchemy import select

    with world.database.write() as session:
        run = session.scalars(select(WorkflowRun).where(WorkflowRun.public_id == run_public_id)).one()
        job = Job(id=f"job_{uuid.uuid4().hex}", type=f"ai.workflow.{stage}", status=job_status, version=0,
                  priority=100, project_id=run.project_id, payload_json="{}", retry_policy=retry_policy, attempts=0,
                  max_attempts=1, progress=0.0, cancel_requested=0, created_at=world.clock(),
                  lease_owner="w" if job_status == "running" else None,
                  lease_expires_at=world.clock() + timedelta(minutes=1) if job_status == "running" else None)
        session.add(job)
        session.flush()
        now = world.clock()
        purposes = {"research": "research_package", "strategy": "content_plan", "script": "script_draft",
                    "factcheck": "fact_check"}
        consumed = authorization_status in ("consumed", "dispatched")
        authorization = AIRunAuthorization(
            public_id=str(uuid.uuid4()), project_id=run.project_id, run_id=run.id, stage=stage,
            model_provider_id="gemini", model_id=MODEL_ID, purpose=purposes[stage], privacy_class="cloud_acknowledged",
            acknowledgement_version=ACKNOWLEDGEMENT_VERSION, max_attempts=1, cost_status="unknown",
            status=authorization_status, created_at=now, expires_at=now + timedelta(minutes=15),
            consumed_by_job_id=job.id if consumed else None, consumed_at=now if consumed else None,
            dispatched_at=now if authorization_status == "dispatched" else None)
        session.add(authorization)
        session.flush()
        attempt = len(list(session.scalars(select(WorkflowStageRun.id).where(
            WorkflowStageRun.run_id == run.id, WorkflowStageRun.stage == stage)))) + 1
        stage_run = WorkflowStageRun(
            public_id=str(uuid.uuid4()), run_id=run.id, stage=stage, attempt=attempt, job_id=job.id,
            authorization_id=authorization.id, agent_spec_id=stage, agent_spec_version=1, agent_spec_sha256="b" * 64,
            model_provider_id="gemini", model_id=MODEL_ID, input_refs_json=json.dumps({}),
            generate_on_blocking=0 if stage == "factcheck" else None, created_at=now, error_category=error_category)
        session.add(stage_run)
        session.flush()
        return stage_run.public_id, job.id, stage_run.id


def db_file_digest(path: Path) -> str:
    """The database file's SHA-256 after a WAL checkpoint (T-RO-2)."""
    import hashlib

    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        connection.close()
    return hashlib.sha256(path.read_bytes()).hexdigest()
