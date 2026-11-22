"""The job types this installation can run (handlers are added per milestone)."""

from __future__ import annotations

from app.config import Settings
from app.jobs.ai_jobs import (
    CredentialCleanupInput,
    CredentialCleanupResult,
    ModelCheckInput,
    ModelCheckResult,
    ProviderTestInput,
    ProviderTestResult,
    credential_cleanup,
    model_check,
    provider_test,
)
from app.jobs.handlers import BackupResult, DemoInput, DemoResult, backup_database, demo_steps
from app.jobs.runtime import HandlerRegistry, JobType, NoInput
from app.jobs.states import RetryPolicy

SYSTEM_BACKUP = JobType(
    "system.backup", backup_database, RetryPolicy.RESUME, payload_model=NoInput, result_model=BackupResult,
    heavy=True, user_startable=True, description="Write a verified backup of the studio database.",
)

#: Started through ``POST /api/v1/ai/providers/{id}/test`` (which checks the provider first), not the
#: generic jobs endpoint. One attempt, no automatic retry: a probe is never repeated silently.
AI_PROVIDER_TEST = JobType(
    "ai.provider_test", provider_test, RetryPolicy.FAIL, payload_model=ProviderTestInput,
    result_model=ProviderTestResult, heavy=False, user_startable=False, max_attempts=1,
    description="Check that an AI provider accepts the configured API key (no text generation).",
)

#: Started through ``POST /api/v1/ai/models/check``; one metadata request, no retry, no generation.
AI_MODEL_CHECK = JobType(
    "ai.model_check", model_check, RetryPolicy.FAIL, payload_model=ModelCheckInput,
    result_model=ModelCheckResult, heavy=False, user_startable=False, max_attempts=1,
    description="Check one AI model's availability from provider metadata (no text generation).",
)

#: Started through ``POST /api/v1/ai/credentials/cleanup`` with an explicit confirmation. Deletes only
#: unused credentials of one provider; never the configured key. One attempt, no automatic retry.
AI_CREDENTIAL_CLEANUP = JobType(
    "ai.credential_cleanup", credential_cleanup, RetryPolicy.FAIL, payload_model=CredentialCleanupInput,
    result_model=CredentialCleanupResult, heavy=False, user_startable=False, max_attempts=1,
    description="Remove a provider's unused AI credentials from Windows Credential Manager (never the active key).",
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
    registry = HandlerRegistry([SYSTEM_BACKUP, AI_PROVIDER_TEST, AI_MODEL_CHECK])
    if settings.enable_ai_workflows:
        # M3.1 workflow stages (spec §2): not even registered while the flag is off, so the worker cannot run them
        # and the stage-start route refuses them. Only the Research stage exists in M3.1-C.
        from app.workflows.research_stage import research_job_type

        registry.register(research_job_type(enabled=True))
    if settings.enable_credential_cleanup:
        # Destructive: not even registered (so the worker cannot run it) unless explicitly enabled.
        registry.register(AI_CREDENTIAL_CLEANUP)
    if settings.enable_demo_jobs:
        for job_type in DEMO_TYPES:
            registry.register(job_type)
    return registry
