"""The job types this installation can run (handlers are added per milestone)."""

from __future__ import annotations

from app.config import Settings
from app.jobs.handlers import backup_database, demo_steps
from app.jobs.runtime import HandlerRegistry, JobType
from app.jobs.states import RetryPolicy

SYSTEM_BACKUP = JobType(
    "system.backup", backup_database, RetryPolicy.RESUME, heavy=True, user_startable=True,
    description="Write a verified backup of the studio database.",
)

DEMO_TYPES = (
    JobType("demo.steps", demo_steps, RetryPolicy.RESUME, heavy=True, user_startable=True,
            description="Demo: steps with progress; resumes after an interruption."),
    JobType("demo.no_retry", demo_steps, RetryPolicy.FAIL, heavy=True, user_startable=True,
            description="Demo: fails if interrupted."),
    JobType("demo.verify", demo_steps, RetryPolicy.VERIFY, heavy=True, user_startable=True,
            description="Demo: needs human verification if interrupted (like an upload)."),
)


def default_registry(settings: Settings) -> HandlerRegistry:
    """Job types available to the worker and, where marked user-startable, to the API."""
    registry = HandlerRegistry([SYSTEM_BACKUP])
    if settings.enable_demo_jobs:
        for job_type in DEMO_TYPES:
            registry.register(job_type)
    return registry
