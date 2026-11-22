"""Jobs and dashboard endpoints."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from app.db.models import Job, JobLog, JobStep, from_utc_text, to_utc_text, utc_now
from app.jobs.queue import JobNotFoundError, JobQueue, JobStateError, UnsafePayloadError
from app.jobs.runtime import HandlerRegistry, InvalidJobInputError
from app.jobs.states import JobStatus
from app.projects.service import public_ids_for_internal_ids
from app.runtime.logging_setup import SecretRedactor
from app.services import system

router = APIRouter(prefix="/api/v1", tags=["jobs"])


class JobOut(BaseModel):
    id: str
    type: str
    status: JobStatus
    progress: float
    progress_note: str | None
    attempts: int
    max_attempts: int
    retry_policy: str
    cancel_requested: bool
    error: str | None
    payload: dict[str, Any]
    result: dict[str, Any] | None
    retry_of: str | None
    project_id: str | None = Field(description="Public project UUID; null for unassigned/system work")
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class StepOut(BaseModel):
    name: str
    status: str
    output_path: str | None
    size_bytes: int | None
    started_at: datetime
    finished_at: datetime | None


class JobDetailOut(JobOut):
    steps: list[StepOut]


class JobListOut(BaseModel):
    jobs: list[JobOut]
    #: Pass as ``cursor`` to get the next (older) page; ``null`` on the last page.
    next_cursor: str | None


CURSOR_SEPARATOR = "~"


def encode_cursor(job: Job) -> str:
    return f"{to_utc_text(job.created_at)}{CURSOR_SEPARATOR}{job.id}"


def decode_cursor(value: str) -> tuple[datetime, str]:
    created, separator, job_id = value.partition(CURSOR_SEPARATOR)
    try:
        if not separator or not job_id.startswith("job_") or len(job_id) > 40:
            raise ValueError
        return from_utc_text(created), job_id
    except ValueError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid cursor") from None


class LogLineOut(BaseModel):
    id: int
    ts: datetime
    level: str
    message: str


class LogPageOut(BaseModel):
    logs: list[LogLineOut]
    #: Pass as ``after`` to fetch the next lines.
    next_after: int


class JobTypeOut(BaseModel):
    name: str
    description: str


class JobCreateIn(BaseModel):
    type: str = Field(min_length=1, max_length=64)
    payload: dict[str, Any] = Field(default_factory=dict)


class JobCountsOut(BaseModel):
    running: int
    queued: int
    needs_verification: int
    failed_recent: int


class WorkerSummaryOut(BaseModel):
    online: bool
    last_seen_at: datetime | None


class DashboardOut(BaseModel):
    counts: JobCountsOut
    recent_jobs: list[JobOut]
    worker: WorkerSummaryOut


#: Defense in depth: stored payloads are validated and results redacted on write, and every
#: string is redacted again on the way out, so rows written by older code are safe to display.
_OUTPUT_REDACTOR = SecretRedactor()


def _safe(value: Any) -> Any:
    return _OUTPUT_REDACTOR.redact_value(value)


def job_out(job: Job, *, public_project_id: str | None) -> JobOut:
    return JobOut(
        id=job.id, type=job.type, status=JobStatus(job.status), progress=job.progress,
        progress_note=job.progress_note, attempts=job.attempts, max_attempts=job.max_attempts,
        retry_policy=job.retry_policy, cancel_requested=bool(job.cancel_requested),
        error=_safe(job.error_redacted) if job.error_redacted else None,
        payload=_safe(json.loads(job.payload_json)),
        result=_safe(json.loads(job.result_json)) if job.result_json else None,
        retry_of=job.retry_of, project_id=public_project_id, created_at=job.created_at, started_at=job.started_at,
        finished_at=job.finished_at,
    )


def _job_outs(request: Request, jobs: list[Job]) -> list[JobOut]:
    project_ids = public_ids_for_internal_ids(request.app.state.database, [job.project_id for job in jobs])
    return [job_out(job, public_project_id=project_ids.get(job.project_id)) for job in jobs]


def _job_out(request: Request, job: Job) -> JobOut:
    return _job_outs(request, [job])[0]


#: Job types whose step artifacts are private (M3.1 spec §7: the API never exposes workflow artifact paths; their
#: hashes are reported by ``GET /api/v1/workflow-stage-runs/{id}``).
PRIVATE_ARTIFACT_TYPE_PREFIX = "ai.workflow."


def step_out(step: JobStep, *, job_type: str = "") -> StepOut:
    output_path = None if job_type.startswith(PRIVATE_ARTIFACT_TYPE_PREFIX) else step.output_path
    return StepOut(name=step.name, status=step.status, output_path=output_path, size_bytes=step.size_bytes,
                   started_at=step.started_at, finished_at=step.finished_at)


def log_out(line: JobLog) -> LogLineOut:
    return LogLineOut(id=line.id, ts=line.ts, level=line.level, message=_safe(line.message_redacted))


def _queue(request: Request) -> JobQueue:
    return request.app.state.queue


def _registry(request: Request) -> HandlerRegistry:
    return request.app.state.registry


def _get(queue: JobQueue, job_id: str) -> Job:
    try:
        return queue.get(job_id)
    except JobNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "job not found") from None


@router.get("/job-types", response_model=list[JobTypeOut])
def job_types(request: Request) -> list[JobTypeOut]:
    """Job types the user may start directly."""
    return [JobTypeOut(name=spec.name, description=spec.description) for spec in _registry(request).user_startable()]


@router.get("/jobs", response_model=JobListOut)
def list_jobs(
    request: Request,
    status_filter: JobStatus | None = Query(default=None, alias="status"),
    job_type: str | None = Query(default=None, alias="type", max_length=64),
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None, max_length=80, description="next_cursor of the previous page"),
) -> JobListOut:
    after = decode_cursor(cursor) if cursor is not None else None
    jobs = _queue(request).list_jobs(status=status_filter, job_type=job_type, limit=limit + 1, after=after)
    page, more = jobs[:limit], len(jobs) > limit
    return JobListOut(jobs=_job_outs(request, page), next_cursor=encode_cursor(page[-1]) if more else None)


@router.post("/jobs", response_model=JobOut, status_code=status.HTTP_201_CREATED)
def create_job(request: Request, body: JobCreateIn) -> JobOut:
    spec = _registry(request).get(body.type)
    if spec is None or not spec.user_startable:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"job type {body.type!r} cannot be started here")
    try:
        job = _registry(request).enqueue(_queue(request), body.type, body.payload)
    except (UnsafePayloadError, InvalidJobInputError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    return _job_out(request, job)


@router.get("/jobs/{job_id}", response_model=JobDetailOut)
def get_job(request: Request, job_id: str) -> JobDetailOut:
    queue = _queue(request)
    job = _get(queue, job_id)
    return JobDetailOut(**_job_out(request, job).model_dump(),
                        steps=[step_out(step, job_type=job.type) for step in queue.steps(job_id)])


@router.get("/jobs/{job_id}/logs", response_model=LogPageOut)
def job_logs(
    request: Request, job_id: str, after: int = Query(default=0, ge=0), limit: int = Query(default=500, ge=1, le=1000),
) -> LogPageOut:
    queue = _queue(request)
    _get(queue, job_id)
    lines = queue.logs(job_id, after=after, limit=limit)
    return LogPageOut(logs=[log_out(line) for line in lines], next_after=lines[-1].id if lines else after)


@router.post("/jobs/{job_id}/cancel", response_model=JobOut)
def cancel_job(request: Request, job_id: str) -> JobOut:
    queue = _queue(request)
    _get(queue, job_id)
    return _job_out(request, queue.request_cancel(job_id))


@router.post("/jobs/{job_id}/retry", response_model=JobOut, status_code=status.HTTP_201_CREATED)
def retry_job(request: Request, job_id: str) -> JobOut:
    queue = _queue(request)
    old = _get(queue, job_id)
    spec = _registry(request).get(old.type)
    if spec is None or not spec.user_startable:
        raise HTTPException(status.HTTP_409_CONFLICT, f"job type {old.type!r} cannot be retried here")
    try:
        return _job_out(request, queue.retry(job_id))
    except JobStateError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None


@router.get("/dashboard", response_model=DashboardOut)
def dashboard(request: Request) -> DashboardOut:
    state = request.app.state
    queue = _queue(request)
    worker = system.worker_status(state.database, offline_after_seconds=state.settings.worker_offline_after_seconds)
    return DashboardOut(
        counts=JobCountsOut(**queue.counts(failed_since=utc_now() - timedelta(hours=24))),
        recent_jobs=_job_outs(request, queue.list_jobs(limit=10)),
        worker=WorkerSummaryOut(online=worker.online, last_seen_at=worker.last_seen_at),
    )
