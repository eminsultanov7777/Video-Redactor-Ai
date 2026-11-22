"""The SQLite-backed job queue (ADR-003).

Every status change is one ``BEGIN IMMEDIATE`` transaction that updates the row
only if its ``status`` and ``version`` are still what the caller read
(compare-and-set) and increments ``version``. A change that loses a race
changes nothing. All methods are synchronous; the worker calls them through
``asyncio.to_thread``. Transactions are short and never span job work.

Restart rule (not a full recovery sweep): a ``running`` job whose lease has
expired becomes ``interrupted`` and then follows its retry policy:
``resume`` → back to ``queued`` while attempts remain (else ``failed``),
``fail`` → ``failed``, ``verify`` → ``needs_verification`` (never retried).
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, func, or_, select, update

from app.db.engine import Database
from app.db.models import Job, JobLog, JobStep, utc_now
from app.jobs.states import (
    TERMINAL_STATUSES,
    JobStatus,
    LogLevel,
    RetryPolicy,
    StepStatus,
    require_transition,
)
from app.runtime.logging_setup import SecretRedactor

MAX_LOG_MESSAGE = 4096
MAX_ERROR_TEXT = 2000
TRUNCATION_MARKER = "[log truncated: line limit reached]"
_SECRET_KEY = re.compile(r"(?i)(token|secret|password|passwd|api[_-]?key|credential|authorization)")


class JobNotFoundError(LookupError):
    pass


class JobStateError(RuntimeError):
    """The requested operation is not valid for the job's current status."""


class UnsafePayloadError(ValueError):
    pass


@dataclass(frozen=True)
class HeartbeatResult:
    lease_ok: bool
    cancel_requested: bool


@dataclass(frozen=True)
class Recovery:
    job_id: str
    status: JobStatus


def new_job_id() -> str:
    return f"job_{uuid.uuid4().hex}"


def _check_payload(value: Any, redactor: SecretRedactor, path: str = "payload") -> None:
    """Job payloads are stored and shown in the UI, so credentials are refused outright:
    secret-named keys anywhere, and any string value that looks like a credential, however
    deeply nested. The error names the location only, never the value."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise UnsafePayloadError(f"{path} keys must be strings")
            if _SECRET_KEY.search(key) or redactor.contains_secret(key):
                raise UnsafePayloadError(f"{path}.{key}: secrets must not be stored in job payloads")
            _check_payload(item, redactor, f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _check_payload(item, redactor, f"{path}[{index}]")
    elif isinstance(value, str) and redactor.contains_secret(value):
        raise UnsafePayloadError(f"{path}: the value looks like a credential; secrets must not be stored in jobs")


class JobQueue:
    def __init__(
        self,
        database: Database,
        *,
        clock: Callable[[], datetime] = utc_now,
        redactor: SecretRedactor | None = None,
        lease_seconds: float = 60.0,
        max_log_lines: int = 5000,
    ) -> None:
        if lease_seconds <= 0 or max_log_lines < 1:
            raise ValueError("lease_seconds and max_log_lines must be positive")
        self.database = database
        self.clock = clock
        self.redactor = redactor or SecretRedactor()
        self.lease = timedelta(seconds=lease_seconds)
        self.max_log_lines = max_log_lines

    # ------------------------------------------------------------------ creation

    def enqueue(
        self,
        job_type: str,
        *,
        retry_policy: RetryPolicy | str,
        payload: Mapping[str, Any] | None = None,
        max_attempts: int = 3,
        priority: int = 100,
        project_id: str | None = None,
        idempotency_key: str | None = None,
        retry_of: str | None = None,
    ) -> Job:
        body, policy = self._validate(payload, retry_policy, max_attempts)
        with self.database.write() as session:
            return self._insert(session, job_type, body, policy, max_attempts=max_attempts, priority=priority,
                                project_id=project_id, idempotency_key=idempotency_key, retry_of=retry_of)

    def enqueue_in(
        self,
        session: Any,
        job_type: str,
        *,
        retry_policy: RetryPolicy | str,
        payload: Mapping[str, Any] | None = None,
        max_attempts: int = 3,
        priority: int = 100,
        project_id: str | None = None,
        idempotency_key: str | None = None,
        retry_of: str | None = None,
    ) -> Job:
        """:meth:`enqueue` inside the caller's open write transaction (M3.1 spec §1.2).

        The validation is identical. Nothing is committed here: the job row (and its log line) become visible only
        when the caller's ``BEGIN IMMEDIATE`` transaction commits, and disappear with it if the caller rolls back, so
        a record that must exist together with its job (a workflow stage run) can never be committed without it. The
        row is flushed so that its ID can be referenced by a foreign key in the same transaction.
        """
        if session is None or not session.in_transaction():
            raise JobStateError("enqueue_in needs an open write transaction")
        body, policy = self._validate(payload, retry_policy, max_attempts)
        job = self._insert(session, job_type, body, policy, max_attempts=max_attempts, priority=priority,
                           project_id=project_id, idempotency_key=idempotency_key, retry_of=retry_of)
        session.flush()
        return job

    def _validate(self, payload: Mapping[str, Any] | None, retry_policy: RetryPolicy | str,
                  max_attempts: int) -> tuple[dict[str, Any], RetryPolicy]:
        body = dict(payload or {})
        _check_payload(body, self.redactor)
        policy = RetryPolicy(retry_policy)
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        return body, policy

    def _insert(self, session: Any, job_type: str, body: dict[str, Any], policy: RetryPolicy, *, max_attempts: int,
                priority: int, project_id: str | None, idempotency_key: str | None, retry_of: str | None) -> Job:
        if idempotency_key is not None:
            existing = session.scalars(select(Job).where(Job.idempotency_key == idempotency_key)).first()
            if existing is not None:
                return existing
        job = Job(
            id=new_job_id(), type=job_type, status=JobStatus.QUEUED.value, version=0, priority=priority,
            project_id=project_id, payload_json=json.dumps(body, sort_keys=True), retry_policy=policy.value,
            attempts=0, max_attempts=max_attempts, progress=0.0, cancel_requested=0,
            idempotency_key=idempotency_key, retry_of=retry_of, created_at=self.clock(),
        )
        session.add(job)
        self._log(session, job.id, LogLevel.INFO, f"queued {job_type}")
        return job

    def retry(self, job_id: str) -> Job:
        """A new job with the same input, linked by ``retry_of``; the old job's history is kept."""
        old = self.get(job_id)
        if JobStatus(old.status) not in (JobStatus.FAILED, JobStatus.CANCELLED):
            raise JobStateError(f"only failed or cancelled jobs can be retried (job is {old.status})")
        return self.enqueue(
            old.type, retry_policy=old.retry_policy, payload=json.loads(old.payload_json),
            max_attempts=old.max_attempts, priority=old.priority, project_id=old.project_id, retry_of=old.id,
        )

    # ------------------------------------------------------------------ worker side

    def claim(self, worker_id: str, *, types: Collection[str]) -> Job | None:
        """Atomically take the next queued job of one of ``types``; ``None`` when there is none."""
        if not types:
            return None
        now = self.clock()
        with self.database.write() as session:
            candidate = session.execute(
                select(Job.id, Job.version, Job.started_at)
                .where(Job.status == JobStatus.QUEUED.value, Job.type.in_(list(types)), Job.cancel_requested == 0)
                .order_by(Job.priority, Job.created_at, Job.id)
                .limit(1)
            ).first()
            if candidate is None:
                return None
            claimed = session.execute(
                update(Job)
                .where(Job.id == candidate.id, Job.version == candidate.version,
                       Job.status == JobStatus.QUEUED.value)
                .values(status=JobStatus.RUNNING.value, version=Job.version + 1, lease_owner=worker_id,
                        lease_expires_at=now + self.lease, heartbeat_at=now, attempts=Job.attempts + 1,
                        started_at=candidate.started_at or now)
            ).rowcount
            if claimed != 1:
                return None
            job = session.get(Job, candidate.id, populate_existing=True)
            assert job is not None
            self._log(session, job.id, LogLevel.INFO, f"attempt {job.attempts} started by worker {worker_id}")
            return job

    def heartbeat(
        self, job_id: str, worker_id: str, *, progress: float | None = None, note: str | None = None
    ) -> HeartbeatResult:
        """Extend the lease. ``lease_ok`` is False when another worker or the restart rule took the job."""
        now = self.clock()
        values: dict[str, Any] = {"lease_expires_at": now + self.lease, "heartbeat_at": now}
        if progress is not None:
            values["progress"] = min(1.0, max(0.0, float(progress)))
        if note is not None:
            values["progress_note"] = self.redactor.redact(note)[:200]
        with self.database.write() as session:
            updated = session.execute(
                update(Job)
                .where(Job.id == job_id, Job.status == JobStatus.RUNNING.value, Job.lease_owner == worker_id)
                .values(**values)
            ).rowcount
            cancel = session.scalar(select(Job.cancel_requested).where(Job.id == job_id))
        return HeartbeatResult(lease_ok=updated == 1, cancel_requested=bool(cancel))

    def finish(
        self,
        job_id: str,
        worker_id: str,
        status: JobStatus | str,
        *,
        result: Mapping[str, Any] | None = None,
        error: str | None = None,
    ) -> bool:
        """End a running job this worker still owns. Returns False if the lease was lost."""
        target = JobStatus(status)
        require_transition(JobStatus.RUNNING, target)
        if target is JobStatus.INTERRUPTED:
            raise JobStateError("interruption is decided by the restart rule, not by a worker")
        now = self.clock()
        with self.database.write() as session:
            values: dict[str, Any] = {
                "status": target.value, "version": Job.version + 1, "finished_at": now,
                "lease_owner": None, "lease_expires_at": None,
            }
            if target is JobStatus.SUCCEEDED:
                values["progress"] = 1.0
            if result is not None:
                values["result_json"] = json.dumps(self.redactor.redact_value(dict(result)), sort_keys=True)
            if error is not None:
                values["error_redacted"] = self.redactor.redact(error)[:MAX_ERROR_TEXT]
            updated = session.execute(
                update(Job)
                .where(Job.id == job_id, Job.status == JobStatus.RUNNING.value, Job.lease_owner == worker_id)
                .values(**values)
            ).rowcount
            if updated == 1:
                level = LogLevel.INFO if target is JobStatus.SUCCEEDED else LogLevel.WARNING
                message = f"{target.value}" + (f": {error}" if error else "")
                self._log(session, job_id, level, message)
        return updated == 1

    def release_lease(self, job_id: str, worker_id: str) -> bool:
        """Graceful worker shutdown: expire the lease now so the restart rule handles the job at once."""
        now = self.clock()
        with self.database.write() as session:
            updated = session.execute(
                update(Job)
                .where(Job.id == job_id, Job.status == JobStatus.RUNNING.value, Job.lease_owner == worker_id)
                .values(lease_expires_at=now - timedelta(microseconds=1))
            ).rowcount
            if updated == 1:
                self._log(session, job_id, LogLevel.WARNING, f"worker {worker_id} stopped while the job was running")
        return updated == 1

    def recover_expired(self) -> list[Recovery]:
        """Apply the restart rule to every running job whose lease has expired."""
        now = self.clock()
        outcomes: list[Recovery] = []
        with self.database.write() as session:
            expired = session.scalars(
                select(Job).where(Job.status == JobStatus.RUNNING.value, Job.lease_expires_at < now)
            ).all()
            for job in expired:
                require_transition(JobStatus.RUNNING, JobStatus.INTERRUPTED)
                target, reason = self._after_interruption(job)
                require_transition(JobStatus.INTERRUPTED, target)
                values: dict[str, Any] = {
                    "status": target.value, "version": Job.version + 2,
                    "lease_owner": None, "lease_expires_at": None,
                }
                if target in TERMINAL_STATUSES or target is JobStatus.NEEDS_VERIFICATION:
                    values["finished_at"] = now
                if reason:
                    values["error_redacted"] = reason
                updated = session.execute(
                    update(Job)
                    .where(Job.id == job.id, Job.version == job.version, Job.status == JobStatus.RUNNING.value)
                    .values(**values)
                ).rowcount
                if updated == 1:
                    self._log(session, job.id, LogLevel.WARNING,
                              f"interrupted (worker {job.lease_owner} stopped renewing its lease); now {target.value}")
                    outcomes.append(Recovery(job.id, target))
        return outcomes

    @staticmethod
    def _after_interruption(job: Job) -> tuple[JobStatus, str | None]:
        if job.cancel_requested:
            return JobStatus.CANCELLED, "cancelled while interrupted"
        policy = RetryPolicy(job.retry_policy)
        if policy is RetryPolicy.VERIFY:
            return JobStatus.NEEDS_VERIFICATION, "interrupted; the outcome must be verified before any retry"
        if policy is RetryPolicy.FAIL:
            return JobStatus.FAILED, "interrupted"
        if job.attempts >= job.max_attempts:
            return JobStatus.FAILED, f"interrupted; all {job.max_attempts} attempts used"
        return JobStatus.QUEUED, None

    # ------------------------------------------------------------------ user side

    def request_cancel(self, job_id: str) -> Job:
        """Cancel a queued job now; ask a running job to stop. Finished jobs are left unchanged."""
        now = self.clock()
        with self.database.write() as session:
            job = session.get(Job, job_id)
            if job is None:
                raise JobNotFoundError(job_id)
            status = JobStatus(job.status)
            if status is JobStatus.QUEUED:
                require_transition(status, JobStatus.CANCELLED)
                job.status, job.version, job.finished_at = JobStatus.CANCELLED.value, job.version + 1, now
                job.cancel_requested = 1
                self._log(session, job_id, LogLevel.WARNING, "cancelled before it started")
            elif status is JobStatus.RUNNING and not job.cancel_requested:
                job.cancel_requested = 1
                self._log(session, job_id, LogLevel.WARNING, "cancellation requested")
        return self.get(job_id)

    # ------------------------------------------------------------------ steps

    def step(self, job_id: str, name: str) -> JobStep | None:
        with self.database.read() as session:
            return session.get(JobStep, (job_id, name))

    def start_step(self, job_id: str, name: str) -> None:
        now = self.clock()
        with self.database.write() as session:
            step = session.get(JobStep, (job_id, name))
            if step is None:
                session.add(JobStep(job_id=job_id, name=name, status=StepStatus.RUNNING.value, started_at=now))
            else:
                step.status, step.started_at, step.finished_at = StepStatus.RUNNING.value, now, None
                step.output_path = step.sha256 = step.size_bytes = None
            self._log(session, job_id, LogLevel.INFO, f"step {name} started")

    def complete_step(
        self, job_id: str, name: str, *, output_path: str | None, sha256: str | None, size_bytes: int | None
    ) -> None:
        with self.database.write() as session:
            step = session.get(JobStep, (job_id, name))
            if step is None:
                raise JobStateError(f"step {name} was never started")
            step.status, step.finished_at = StepStatus.SUCCEEDED.value, self.clock()
            step.output_path, step.sha256, step.size_bytes = output_path, sha256, size_bytes
            self._log(session, job_id, LogLevel.INFO, f"step {name} succeeded")

    # ------------------------------------------------------------------ logs

    def log(self, job_id: str, level: LogLevel | str, message: str) -> None:
        with self.database.write() as session:
            self._log(session, job_id, LogLevel(level), message)

    def _log(self, session: Any, job_id: str, level: LogLevel, message: str) -> None:
        count = session.scalar(select(func.count()).select_from(JobLog).where(JobLog.job_id == job_id)) or 0
        if count > self.max_log_lines:
            return
        if count == self.max_log_lines:
            level, message = LogLevel.WARNING, TRUNCATION_MARKER
        else:
            message = self.redactor.redact(message)
            if len(message) > MAX_LOG_MESSAGE:
                message = message[: MAX_LOG_MESSAGE - 12] + " [truncated]"
        session.add(JobLog(job_id=job_id, ts=self.clock(), level=level.value, message_redacted=message))

    # ------------------------------------------------------------------ reads

    def get(self, job_id: str) -> Job:
        with self.database.read() as session:
            job = session.get(Job, job_id)
        if job is None:
            raise JobNotFoundError(job_id)
        return job

    def steps(self, job_id: str) -> list[JobStep]:
        with self.database.read() as session:
            return list(session.scalars(select(JobStep).where(JobStep.job_id == job_id).order_by(JobStep.started_at)))

    def logs(self, job_id: str, *, after: int = 0, limit: int = 500) -> list[JobLog]:
        with self.database.read() as session:
            return list(session.scalars(
                select(JobLog).where(JobLog.job_id == job_id, JobLog.id > after).order_by(JobLog.id).limit(limit)
            ))

    def list_jobs(
        self, *, status: str | None = None, job_type: str | None = None, limit: int = 50,
        after: tuple[datetime, str] | None = None,
    ) -> list[Job]:
        """Newest first, ordered by ``(created_at, id)`` descending.

        ``after`` is the ``(created_at, id)`` of the last job of the previous page; the keyset
        predicate matches the ordering exactly, so jobs sharing a timestamp are never skipped
        or repeated across pages.
        """
        query = select(Job)
        if status is not None:
            query = query.where(Job.status == JobStatus(status).value)
        if job_type is not None:
            query = query.where(Job.type == job_type)
        if after is not None:
            created_at, job_id = after
            query = query.where(or_(Job.created_at < created_at,
                                    and_(Job.created_at == created_at, Job.id < job_id)))
        with self.database.read() as session:
            return list(session.scalars(query.order_by(Job.created_at.desc(), Job.id.desc()).limit(limit)))

    def counts(self, *, failed_since: datetime) -> dict[str, int]:
        with self.database.read() as session:
            by_status = dict(session.execute(select(Job.status, func.count()).group_by(Job.status)).all())
            failed_recent = session.scalar(
                select(func.count()).select_from(Job)
                .where(Job.status == JobStatus.FAILED.value, Job.finished_at >= failed_since)
            ) or 0
        return {
            "running": by_status.get(JobStatus.RUNNING.value, 0),
            "queued": by_status.get(JobStatus.QUEUED.value, 0),
            "needs_verification": by_status.get(JobStatus.NEEDS_VERIFICATION.value, 0),
            "failed_recent": failed_recent,
        }
