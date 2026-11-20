"""Job statuses, retry policies and the only allowed status transitions."""

from __future__ import annotations

from enum import StrEnum


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    NEEDS_VERIFICATION = "needs_verification"


class RetryPolicy(StrEnum):
    #: Interrupted jobs are requeued and resume after their last verified step.
    RESUME = "resume"
    #: Interrupted jobs fail with reason ``interrupted``.
    FAIL = "fail"
    #: Interrupted jobs wait for a human to verify the outcome (e.g. uploads); never retried.
    VERIFY = "verify"


class StepStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"


class LogLevel(StrEnum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


TERMINAL_STATUSES = frozenset({JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED})
ACTIVE_STATUSES = frozenset({JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.INTERRUPTED})

#: Every allowed move. Anything else is a programming error.
TRANSITIONS: frozenset[tuple[JobStatus, JobStatus]] = frozenset({
    (JobStatus.QUEUED, JobStatus.RUNNING),
    (JobStatus.QUEUED, JobStatus.CANCELLED),
    (JobStatus.RUNNING, JobStatus.SUCCEEDED),
    (JobStatus.RUNNING, JobStatus.FAILED),
    (JobStatus.RUNNING, JobStatus.CANCELLED),
    (JobStatus.RUNNING, JobStatus.INTERRUPTED),
    (JobStatus.INTERRUPTED, JobStatus.QUEUED),
    (JobStatus.INTERRUPTED, JobStatus.FAILED),
    (JobStatus.INTERRUPTED, JobStatus.NEEDS_VERIFICATION),
    (JobStatus.INTERRUPTED, JobStatus.CANCELLED),
    (JobStatus.NEEDS_VERIFICATION, JobStatus.SUCCEEDED),
    (JobStatus.NEEDS_VERIFICATION, JobStatus.FAILED),
})


class InvalidJobTransitionError(ValueError):
    pass


def require_transition(source: JobStatus | str, target: JobStatus | str) -> None:
    pair = (JobStatus(source), JobStatus(target))
    if pair not in TRANSITIONS:
        raise InvalidJobTransitionError(f"job cannot move from {pair[0]} to {pair[1]}")


def sql_in(values: type[StrEnum]) -> str:
    return ", ".join(f"'{value.value}'" for value in values)
