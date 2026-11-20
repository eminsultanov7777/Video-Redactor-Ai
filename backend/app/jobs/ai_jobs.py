"""AI job handlers (M2 Batch 6).

``ai.provider_test`` checks that a provider accepts the configured API key. It
runs in the worker on the M1 job runner, never in an API request:

* The payload holds only the provider ID and a timeout. The credential is read
  from the OS SecretStore by the gateway when the job executes and never
  appears in the payload, the result, the job log or the error text.
* The gateway makes exactly one metadata request through the adapter's
  ``test_connection()`` (no text generation) and writes one ``provider_test``
  ledger row for it, with no model and unavailable usage and cost.
* The provider's last-test status is updated afterwards, but only if the key
  that was tested is still the configured key and the job has not been asked to
  cancel. The cancellation check and the status write happen in the same
  ``BEGIN IMMEDIATE`` transaction as ``JobQueue.request_cancel`` would, so a
  cancelled job can never leave a new test result behind. A cancel requested
  after the result was stored still ends the job ``cancelled``; the stored
  result then describes a probe that had already completed.
* There is no automatic retry (``RetryPolicy.FAIL``, one attempt) and no
  fallback to another provider.
"""

from __future__ import annotations

from typing import Literal, Protocol, runtime_checkable
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import exists, select, update

from app.ai.contracts import ModelId, ModelReference, ProviderId, UsageAttribution
from app.ai.credentials import CLEANUP_MIN_AGE, CleanupCounts, delete_unused_credentials
from app.ai.errors import ProviderError, ProviderErrorCategory
from app.ai.ledger import MODEL_CHECK_PURPOSE, PROVIDER_TEST_PURPOSE
from app.ai.ownership import CredentialOwnershipError
from app.ai.secrets import SecretStore, SecretStoreUnavailableError
from app.db.engine import Database
from app.db.models import AIModel, AIProvider, Job, utc_now
from app.jobs.runtime import JobCancelled, JobContext, run_owned_thread

DEFAULT_TEST_TIMEOUT_SECONDS = 30.0
MAX_TEST_TIMEOUT_SECONDS = 120.0


class ProviderTestInput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    provider_id: ProviderId
    timeout_seconds: float = Field(default=DEFAULT_TEST_TIMEOUT_SECONDS, gt=0, le=MAX_TEST_TIMEOUT_SECONDS)


class ProviderTestResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_id: ProviderId
    status: str = Field(pattern=r"^succeeded$")


class ProviderTestFailed(Exception):
    """The probe failed; the message is the fixed public text for the error category."""

    def __init__(self, category: ProviderErrorCategory, message: str) -> None:
        super().__init__(f"provider test failed ({category.value}): {message}")
        self.category = category


def _current_secret_ref(database: Database, provider_id: str) -> str | None:
    with database.read() as session:
        row = session.get(AIProvider, provider_id)
        return row.secret_ref if row is not None else None


RecordOutcome = Literal["stored", "key_changed", "cancelled"]


def _record_status(
    database: Database, provider_id: str, secret_ref: str | None, error_code: str | None, job_id: str,
) -> RecordOutcome:
    """Store the test outcome unless the job was asked to cancel or the tested key was replaced.

    Both conditions are checked inside the write transaction, which serializes with
    ``JobQueue.request_cancel``: there is no window between the check and the write.
    """
    with database.write() as session:
        if session.scalar(select(exists().where(Job.id == job_id, Job.cancel_requested == 1))):
            return "cancelled"
        if secret_ref is None:
            return "key_changed"
        result = session.execute(
            update(AIProvider).where(AIProvider.id == provider_id, AIProvider.secret_ref == secret_ref).values(
                last_test_status="succeeded" if error_code is None else "failed",
                last_tested_at=utc_now(), last_test_error_code=error_code,
            )
        )
        return "stored" if result.rowcount == 1 else "key_changed"


async def _store_outcome(ctx: JobContext, provider_id: str, secret_ref: str | None, error_code: str | None) -> bool:
    """Record the probe outcome; stop as cancelled instead if cancellation was requested first."""
    ctx.check_cancelled()  # a cancellation the worker has already seen
    outcome = await run_owned_thread(
        _record_status, ctx.queue.database, provider_id, secret_ref, error_code, ctx.job.id,
    )
    if outcome == "cancelled":  # requested but not yet seen by the lease keeper
        raise JobCancelled from None
    return outcome == "stored"


async def provider_test(ctx: JobContext) -> ProviderTestResult:
    options = ProviderTestInput.model_validate(ctx.payload)
    gateway = ctx.ai_gateway
    if gateway is None:
        raise ProviderTestFailed(ProviderErrorCategory.CONFIGURATION, "the AI gateway is not available")
    database = ctx.queue.database
    tested_ref = await run_owned_thread(_current_secret_ref, database, options.provider_id)
    attribution = UsageAttribution(
        purpose=PROVIDER_TEST_PURPOSE,
        gateway_request_id=uuid4(),
        # One outbound attempt per job attempt; a duplicate key is refused by the ledger.
        idempotency_key=f"provider_test:{ctx.job.id}:{ctx.job.attempts}",
        job_id=ctx.job.id,
        project_id=ctx.job.project_id,
    )
    await ctx.log(f"testing the connection to {options.provider_id}")
    try:
        health = await gateway.test_provider(
            options.provider_id, attribution=attribution, timeout_seconds=options.timeout_seconds,
        )
        if not health.available:
            raise ProviderError(ProviderErrorCategory.PROVIDER_UNAVAILABLE, provider_id=options.provider_id)
    except ProviderError as exc:
        if exc.category is ProviderErrorCategory.CANCELLED:
            raise ProviderTestFailed(exc.category, str(exc)) from None  # status left unchanged
        await _store_outcome(ctx, options.provider_id, tested_ref, exc.category.value)
        raise ProviderTestFailed(exc.category, str(exc)) from None
    stored = await _store_outcome(ctx, options.provider_id, tested_ref, None)
    if not stored:
        await ctx.log("the API key changed during the test; the provider status was not updated")
    await ctx.log(f"{options.provider_id} accepted the API key")
    try:
        ctx.check_cancelled()
    except JobCancelled:
        await ctx.log("the test result was recorded before the cancellation request")
        raise
    return ProviderTestResult(provider_id=options.provider_id, status="succeeded")


# --------------------------------------------------------------------------- ai.model_check


class ModelCheckInput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    model_id: ModelId
    timeout_seconds: float = Field(default=DEFAULT_TEST_TIMEOUT_SECONDS, gt=0, le=MAX_TEST_TIMEOUT_SECONDS)


class ModelCheckResult(BaseModel):
    # Frozen: the availability/reason invariant is checked at construction, so a valid result
    # must not be mutated into an invalid one afterwards.
    model_config = ConfigDict(extra="forbid", frozen=True)

    model_id: ModelId
    availability: Literal["available", "unavailable"]
    #: Why an unavailable model is unavailable; ``None`` when available.
    reason: Literal["not_found", "no_text_generation"] | None = None
    #: False when the key changed during the check, so the answer was not stored.
    recorded: bool

    @model_validator(mode="after")
    def reason_matches_availability(self) -> "ModelCheckResult":
        # Same invariant as ``ModelAvailability``: the specific reason lives in this job result
        # (and log); ``GET /api/v1/ai/models`` exposes only the generic availability.
        if (self.availability == "unavailable") != (self.reason is not None):
            raise ValueError("an unavailable result needs a reason; an available result has none")
        return self


class ModelCheckFailed(Exception):
    """The check was inconclusive; the message is the fixed public text for the error category."""

    def __init__(self, category: ProviderErrorCategory, message: str) -> None:
        super().__init__(f"model check failed ({category.value}): {message}")
        self.category = category


def _model_target(database: Database, model_id: str) -> tuple[str, str | None] | None:
    """The model's provider and that provider's current key reference, read before the check."""
    with database.read() as session:
        model = session.get(AIModel, model_id)
        if model is None:
            return None
        provider = session.get(AIProvider, model.provider_id)
        return model.provider_id, provider.secret_ref if provider is not None else None


def _record_availability(
    database: Database, model_id: str, provider_id: str, secret_ref: str | None, available: bool, job_id: str,
) -> RecordOutcome:
    """Store a definite answer unless the job was asked to cancel or the checked key was replaced.

    Same transaction rule as :func:`_record_status`: cancellation and key are re-checked inside
    the write, which serializes with ``JobQueue.request_cancel`` and with key changes.
    """
    with database.write() as session:
        if session.scalar(select(exists().where(Job.id == job_id, Job.cancel_requested == 1))):
            return "cancelled"
        if secret_ref is None or session.scalar(
            select(AIProvider.secret_ref).where(AIProvider.id == provider_id)
        ) != secret_ref:
            return "key_changed"
        result = session.execute(
            update(AIModel).where(AIModel.id == model_id, AIModel.provider_id == provider_id).values(
                availability="available" if available else "unavailable", last_validated_at=utc_now(),
            )
        )
        return "stored" if result.rowcount == 1 else "key_changed"


async def model_check(ctx: JobContext) -> ModelCheckResult:
    """Check one model's availability from provider metadata. Inconclusive results change nothing."""
    options = ModelCheckInput.model_validate(ctx.payload)
    gateway = ctx.ai_gateway
    if gateway is None:
        raise ModelCheckFailed(ProviderErrorCategory.CONFIGURATION, "the AI gateway is not available")
    database = ctx.queue.database
    target = await run_owned_thread(_model_target, database, options.model_id)
    if target is None:
        raise ModelCheckFailed(ProviderErrorCategory.CONFIGURATION, "the model is not registered")
    provider_id, checked_ref = target
    attribution = UsageAttribution(
        purpose=MODEL_CHECK_PURPOSE,
        gateway_request_id=uuid4(),
        idempotency_key=f"model_check:{ctx.job.id}:{ctx.job.attempts}",
        job_id=ctx.job.id,
        project_id=ctx.job.project_id,
    )
    await ctx.log(f"checking whether {options.model_id} is available")
    try:
        answer = await gateway.check_model(
            ModelReference(provider_id=provider_id, model_id=options.model_id),
            attribution=attribution, timeout_seconds=options.timeout_seconds,
        )
    except ProviderError as exc:
        # Inconclusive: the stored availability is left exactly as it was.
        raise ModelCheckFailed(exc.category, str(exc)) from None
    ctx.check_cancelled()  # a cancellation the worker has already seen
    outcome = await run_owned_thread(
        _record_availability, database, options.model_id, provider_id, checked_ref, answer.available, ctx.job.id,
    )
    if outcome == "cancelled":  # requested but not yet seen by the lease keeper
        raise JobCancelled from None
    availability = "available" if answer.available else "unavailable"
    if outcome == "stored":
        await ctx.log({
            None: f"{options.model_id} is listed for text generation by the provider's model metadata",
            "no_text_generation": f"{options.model_id} exists but its metadata does not offer text generation",
            "not_found": f"the provider reported {options.model_id} as not found",
        }[answer.reason])
    else:
        await ctx.log("the API key changed during the check; the model's availability was not updated")
    try:
        ctx.check_cancelled()
    except JobCancelled:
        await ctx.log("the check result was recorded before the cancellation request")
        raise
    return ModelCheckResult(model_id=options.model_id, availability=availability, reason=answer.reason,
                            recorded=outcome == "stored")


# -- ai.credential_cleanup (Batch 8.4) --------------------------------------------------------


class CredentialCleanupInput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    provider_id: ProviderId


class CredentialCleanupResult(BaseModel):
    """Counts only: no target name, namespace, opaque reference or credential value."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider_id: ProviderId
    deleted: int = Field(ge=0)
    #: Written within the safety window; kept.
    skipped_recent: int = Field(ge=0)
    #: The credential store reported no usable write time; kept.
    skipped_unknown_time: int = Field(ge=0)
    #: Became the configured key before it could be deleted; kept.
    skipped_active: int = Field(ge=0)
    #: The OS credential store refused the deletion; kept, the cleanup can be run again.
    failed: int = Field(ge=0)


class CredentialCleanupFailed(Exception):
    """The cleanup could not run; the message is fixed public text."""


@runtime_checkable
class SecretStoreSource(Protocol):
    def secret_store(self) -> SecretStore: ...


def _cleanup_summary(provider_id: str, counts: CleanupCounts) -> str:
    minutes = int(CLEANUP_MIN_AGE.total_seconds() // 60)
    return (f"{provider_id}: removed {counts.deleted} unused credential(s); kept {counts.skipped_recent} written "
            f"in the last {minutes} minutes, {counts.skipped_unknown_time} with an unknown write time, "
            f"{counts.skipped_active} that became the configured key, {counts.failed} the credential store "
            "could not remove")


async def credential_cleanup(ctx: JobContext) -> CredentialCleanupResult:
    """Delete one provider's unused credentials. Started only by an explicit user request."""
    options = CredentialCleanupInput.model_validate(ctx.payload)
    source = ctx.ai_gateway
    if not isinstance(source, SecretStoreSource):
        raise CredentialCleanupFailed("the OS credential store is not available to the worker")
    minutes = int(CLEANUP_MIN_AGE.total_seconds() // 60)
    await ctx.log(f"removing this installation's unused {options.provider_id} credentials older than {minutes} "
                  "minutes; the configured key and legacy shared-format credentials are never removed")
    try:
        store = await run_owned_thread(source.secret_store)
        counts = await run_owned_thread(
            delete_unused_credentials, ctx.queue.database, store, options.provider_id, job_id=ctx.job.id,
        )
    except CredentialOwnershipError:
        raise CredentialCleanupFailed("AI credentials are locked: credential ownership is not resolved") from None
    except SecretStoreUnavailableError:
        raise CredentialCleanupFailed("the OS credential store is unavailable") from None
    except Exception:
        raise CredentialCleanupFailed("the OS credential store operation failed") from None
    await ctx.log(_cleanup_summary(options.provider_id, counts))
    if counts.cancelled:  # requested but not yet seen by the lease keeper; the rest was left untouched
        await ctx.log("cancelled before every unused credential was handled; the rest were kept")
        raise JobCancelled from None
    try:
        ctx.check_cancelled()
    except JobCancelled:
        await ctx.log("the deletions above happened before the cancellation request")
        raise
    return CredentialCleanupResult(provider_id=options.provider_id, deleted=counts.deleted,
                                   skipped_recent=counts.skipped_recent,
                                   skipped_unknown_time=counts.skipped_unknown_time,
                                   skipped_active=counts.skipped_active, failed=counts.failed)


__all__ = [
    "CredentialCleanupFailed", "CredentialCleanupInput", "CredentialCleanupResult", "ModelCheckFailed",
    "ModelCheckInput", "ModelCheckResult", "ProviderTestFailed", "ProviderTestInput", "ProviderTestResult",
    "credential_cleanup", "model_check", "provider_test",
]
