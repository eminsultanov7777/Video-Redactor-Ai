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
  that was tested is still the configured key; a cancelled probe leaves the
  status unchanged.
* There is no automatic retry (``RetryPolicy.FAIL``, one attempt) and no
  fallback to another provider.
"""

from __future__ import annotations

from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import update

from app.ai.contracts import ProviderId, UsageAttribution
from app.ai.errors import ProviderError, ProviderErrorCategory
from app.ai.ledger import PROVIDER_TEST_PURPOSE
from app.db.engine import Database
from app.db.models import AIProvider, utc_now
from app.jobs.runtime import JobContext, run_owned_thread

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


def _record_status(database: Database, provider_id: str, secret_ref: str | None, error_code: str | None) -> bool:
    """Store the test outcome if the tested key is still configured; returns whether it was stored."""
    if secret_ref is None:
        return False
    with database.write() as session:
        result = session.execute(
            update(AIProvider).where(AIProvider.id == provider_id, AIProvider.secret_ref == secret_ref).values(
                last_test_status="succeeded" if error_code is None else "failed",
                last_tested_at=utc_now(), last_test_error_code=error_code,
            )
        )
        return result.rowcount == 1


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
        await run_owned_thread(_record_status, database, options.provider_id, tested_ref, exc.category.value)
        raise ProviderTestFailed(exc.category, str(exc)) from None
    stored = await run_owned_thread(_record_status, database, options.provider_id, tested_ref, None)
    if not stored:
        await ctx.log("the API key changed during the test; the provider status was not updated")
    await ctx.log(f"{options.provider_id} accepted the API key")
    ctx.check_cancelled()
    return ProviderTestResult(provider_id=options.provider_id, status="succeeded")


__all__ = ["ProviderTestFailed", "ProviderTestInput", "ProviderTestResult", "provider_test"]
