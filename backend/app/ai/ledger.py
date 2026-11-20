"""Transactional persistence for one record per actual provider attempt."""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.ai.contracts import UsageAttribution
from app.ai.manager import PriceSnapshot, ResolvedModel
from app.db.engine import Database
from app.db.models import AI_MODEL_LESS_PURPOSE, AIUsage, utc_now

PROVIDER_TEST_PURPOSE = AI_MODEL_LESS_PURPOSE
#: A model-metadata availability check (M2 Batch 8.2); always names its real model.
MODEL_CHECK_PURPOSE = "model_check"


class LedgerError(RuntimeError):
    """Safe ledger failure; database exception details are intentionally hidden."""

    def __init__(self) -> None:
        super().__init__("AI usage accounting could not be persisted safely.")


class DuplicateAttemptError(LedgerError):
    """The caller's idempotency key already identifies an outbound attempt."""

    def __init__(self) -> None:
        RuntimeError.__init__(self, "An AI attempt with this idempotency key already exists.")


class UsageLedger:
    def __init__(self, database: Database) -> None:
        self._database = database

    def begin_attempt(
        self,
        resolved: ResolvedModel,
        attribution: UsageAttribution,
        attempt_id: str,
    ) -> None:
        """Insert the durable started row before any provider call can be made."""
        price = resolved.price
        row = AIUsage(
            id=attempt_id,
            idempotency_key=attribution.idempotency_key,
            provider_id=resolved.provider_id,
            model_id=resolved.model.reference.model_id,
            requested_at=utc_now(),
            outcome="started",
            usage_source="unavailable",
            cost_source="unavailable",
            price_input_nano_units_per_million=price.input_price_nano_units_per_million,
            price_output_nano_units_per_million=price.output_price_nano_units_per_million,
            price_cached_input_nano_units_per_million=price.cached_input_price_nano_units_per_million,
            price_currency=price.currency,
            price_effective_at=price.effective_at,
            price_source=price.source,
            job_id=attribution.job_id,
            project_id=attribution.project_id,
            purpose=attribution.purpose,
            gateway_request_id=str(attribution.gateway_request_id),
        )
        try:
            with self._database.write() as session:
                existing = session.scalar(
                    select(AIUsage.id).where(AIUsage.idempotency_key == attribution.idempotency_key)
                )
                if existing is not None:
                    raise DuplicateAttemptError()
                session.add(row)
                session.flush()
        except DuplicateAttemptError:
            raise
        except IntegrityError:
            # A competing request is serialized by BEGIN IMMEDIATE and observed above;
            # remaining integrity failures indicate invalid ledger attribution/schema state.
            raise LedgerError() from None
        except Exception:
            raise LedgerError() from None

    def begin_provider_test(
        self,
        provider_id: str,
        attribution: UsageAttribution,
        attempt_id: str,
    ) -> None:
        """Insert the started row of a model-less connectivity probe (purpose ``provider_test``).

        No model, price snapshot, token count or cost is recorded: the probe authenticates
        without generation, so none of those facts exist. The schema allows a NULL model only
        for this purpose.
        """
        if attribution.purpose != PROVIDER_TEST_PURPOSE:
            raise LedgerError()
        self._insert(AIUsage(
            id=attempt_id,
            idempotency_key=attribution.idempotency_key,
            provider_id=provider_id,
            model_id=None,
            requested_at=utc_now(),
            outcome="started",
            usage_source="unavailable",
            cost_source="unavailable",
            job_id=attribution.job_id,
            project_id=attribution.project_id,
            purpose=attribution.purpose,
            gateway_request_id=str(attribution.gateway_request_id),
        ), attribution.idempotency_key)

    def begin_model_check(
        self, provider_id: str, model_id: str, attribution: UsageAttribution, attempt_id: str,
    ) -> None:
        """Insert the started row of a model-metadata check (purpose ``model_check``).

        The real model is recorded. No price snapshot, token count or cost: the check reads
        metadata only, so no usage exists to price.
        """
        if attribution.purpose != MODEL_CHECK_PURPOSE:
            raise LedgerError()
        self._insert(AIUsage(
            id=attempt_id,
            idempotency_key=attribution.idempotency_key,
            provider_id=provider_id,
            model_id=model_id,
            requested_at=utc_now(),
            outcome="started",
            usage_source="unavailable",
            cost_source="unavailable",
            job_id=attribution.job_id,
            project_id=attribution.project_id,
            purpose=attribution.purpose,
            gateway_request_id=str(attribution.gateway_request_id),
        ), attribution.idempotency_key)

    def _insert(self, row: AIUsage, idempotency_key: str) -> None:
        try:
            with self._database.write() as session:
                existing = session.scalar(select(AIUsage.id).where(AIUsage.idempotency_key == idempotency_key))
                if existing is not None:
                    raise DuplicateAttemptError()
                session.add(row)
                session.flush()
        except DuplicateAttemptError:
            raise
        except Exception:
            raise LedgerError() from None

    def finish_attempt(
        self,
        attempt_id: str,
        *,
        outcome: str,
        error_category: str | None = None,
        provider_request_id: str | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        cached_input_tokens: int | None = None,
        usage_source: str = "unavailable",
        cost_nano_units: int | None = None,
        currency: str | None = None,
        cost_source: str = "unavailable",
        completed_at: datetime | None = None,
    ) -> None:
        """CAS-update a started attempt once; terminal ledger state is never overwritten."""
        values = {
            "outcome": outcome,
            "error_category": error_category,
            "provider_request_id": provider_request_id,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cached_input_tokens": cached_input_tokens,
            "usage_source": usage_source,
            "cost_nano_units": cost_nano_units,
            "currency": currency,
            "cost_source": cost_source,
            "completed_at": completed_at or utc_now(),
        }
        try:
            with self._database.write() as session:
                result = session.execute(
                    update(AIUsage)
                    .where(AIUsage.id == attempt_id, AIUsage.outcome == "started")
                    .values(**values)
                )
                if result.rowcount != 1:
                    raise LedgerError()
        except LedgerError:
            raise
        except Exception:
            raise LedgerError() from None


__all__ = ["DuplicateAttemptError", "LedgerError", "PROVIDER_TEST_PURPOSE", "UsageLedger", "MODEL_CHECK_PURPOSE"]
