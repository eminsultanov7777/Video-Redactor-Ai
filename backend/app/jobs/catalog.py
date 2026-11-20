"""The job types this installation can run (handlers are added per milestone)."""

from __future__ import annotations

from app.config import Settings
from app.jobs.handlers import BackupResult, DemoInput, DemoResult, backup_database, demo_steps
from app.jobs.runtime import HandlerRegistry, JobType, NoInput
from app.jobs.states import RetryPolicy

SYSTEM_BACKUP = JobType(
    "system.backup", backup_database, RetryPolicy.RESUME, payload_model=NoInput, result_model=BackupResult,
    heavy=True, user_startable=True, description="Write a verified backup of the studio database.",
)

DEMO_TYPES = tuple(
    JobType(name, demo_steps, policy, payload_model=DemoInput, result_model=DemoResult, heavy=True,
            user_startable=True, description=description)
    for name, policy, description in (
        ("demo.steps", RetryPolicy.RESUME, "Demo: steps with progress; resumes after an interruption."),
        ("demo.no_retry", RetryPolicy.FAIL, "Demo: fails if interrupted."),
        ("demo.verify", RetryPolicy.VERIFY, "Demo: needs human verification if interrupted (like an upload)."),
    )
)


def default_registry(settings: Settings) -> HandlerRegistry:
    """Job types available to the worker and, where marked user-startable, to the API."""
    registry = HandlerRegistry([SYSTEM_BACKUP])
    if settings.enable_demo_jobs:
        for job_type in DEMO_TYPES:
            registry.register(job_type)
    return registry
