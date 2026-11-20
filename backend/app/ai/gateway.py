"""Provider-independent orchestration with pre-dispatch, per-attempt accounting."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from threading import Lock
from uuid import uuid4

from pydantic import SecretStr, ValidationError

from app.ai.adapters.base import ModelAvailabilityChecker, ProviderAdapter
from app.ai.contracts import (
    GenerationRequest,
    GenerationResponse,
    ModelAvailability,
    ModelInfo,
    ModelReference,
    ProviderHealth,
    UsageAttribution,
    UsageSource,
    validate_timeout,
)
from app.ai.errors import ProviderError, ProviderErrorCategory
from app.ai.ledger import MODEL_CHECK_PURPOSE, PROVIDER_TEST_PURPOSE, DuplicateAttemptError, LedgerError, UsageLedger
from app.ai.manager import ProviderManager, ResolvedModel
from app.ai.pricing import SQLITE_INT64_MAX, CostOverflowError, calculate_cost_nano_units
from app.ai.secrets import (
    SecretNotFoundError,
    SecretStore,
    SecretStoreError,
)

SecretStoreFactory = Callable[[], SecretStore]


class GatewayAccountingError(RuntimeError):
    """The provider outcome could not be durably finalized in the local ledger."""

    def __init__(self) -> None:
        super().__init__("AI usage accounting could not be finalized; do not retry this attempt automatically.")


async def _run_owned_thread(function, *args, **kwargs):
    """Wait for a local DB/credential operation even if its caller is cancelled."""
    task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # Match JobContext.run_blocking: don't abandon a side-effecting DB operation.
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        raise


class SQLAlchemyModelGateway:
    """Single-attempt gateway; it never retries or silently changes providers."""

    def __init__(
        self,
        manager: ProviderManager,
        ledger: UsageLedger,
        *,
        secret_store_factory: SecretStoreFactory,
    ) -> None:
        self._manager = manager
        self._ledger = ledger
        self._secret_store_factory = secret_store_factory
        self._secret_store: SecretStore | None = None
        self._secret_store_lock = Lock()

    def resolve_model(self, reference: ModelReference) -> ModelInfo:
        return self._manager.resolve_model(reference)

    def secret_store(self) -> SecretStore:
        """The process's lazily created SecretStore, shared with key administration."""
        return self._get_secret_store()

    def reset_secret_store(self) -> None:
        """Forget the cached SecretStore (after an ownership change); the next use resolves it again."""
        with self._secret_store_lock:
            self._secret_store = None

    def _get_secret_store(self) -> SecretStore:
        if self._secret_store is None:
            with self._secret_store_lock:
                if self._secret_store is None:
                    self._secret_store = self._secret_store_factory()
        return self._secret_store

    async def generate(
        self,
        request: GenerationRequest,
        *,
        attribution: UsageAttribution,
        timeout_seconds: float,
    ) -> GenerationResponse:
        try:
            validate_timeout(timeout_seconds)
        except (TypeError, ValueError):
            raise ProviderError(ProviderErrorCategory.INVALID_REQUEST) from None

        try:
            resolved, adapter = await asyncio.to_thread(
                self._manager.resolve_for_generation, request.model,
            )
            request.validate_for(resolved.model)
        except ProviderError:
            raise
        except (TypeError, ValueError, ValidationError):
            raise ProviderError(
                ProviderErrorCategory.INVALID_REQUEST, provider_id=request.model.provider_id,
            ) from None

        secret_reference = resolved.secret_reference
        if secret_reference is None:
            raise ProviderError(
                ProviderErrorCategory.CONFIGURATION, provider_id=resolved.provider_id,
            )
        try:
            secret_store = await asyncio.to_thread(self._get_secret_store)
            credential = await asyncio.to_thread(secret_store.get, secret_reference)
            if not isinstance(credential, SecretStr):
                raise TypeError("SecretStore returned an invalid credential value")
        except SecretNotFoundError:
            raise ProviderError(
                ProviderErrorCategory.CONFIGURATION, provider_id=resolved.provider_id,
            ) from None
        except SecretStoreError:
            raise ProviderError(
                ProviderErrorCategory.CONFIGURATION, provider_id=resolved.provider_id,
            ) from None
        except Exception:
            raise ProviderError(
                ProviderErrorCategory.CONFIGURATION, provider_id=resolved.provider_id,
            ) from None

        attempt_id = str(uuid4())
        try:
            await _run_owned_thread(self._ledger.begin_attempt, resolved, attribution, attempt_id)
        except DuplicateAttemptError:
            raise ProviderError(
                ProviderErrorCategory.INVALID_REQUEST, provider_id=resolved.provider_id,
            ) from None
        except asyncio.CancelledError:
            # The insert may have committed while cancellation was being delivered.
            try:
                await _run_owned_thread(
                    self._ledger.finish_attempt, attempt_id, outcome="cancelled", error_category="cancelled",
                )
            except LedgerError:
                pass
            raise
        except LedgerError:
            raise GatewayAccountingError() from None

        try:
            try:
                response = await adapter.generate(
                    request,
                    resolved.model,
                    credential=credential,
                    timeout_seconds=timeout_seconds,
                )
                if not isinstance(response, GenerationResponse):
                    response = GenerationResponse.model_validate(response, strict=True)
                if any(
                    count is not None and count > SQLITE_INT64_MAX
                    for count in (response.input_tokens, response.output_tokens, response.cached_input_tokens)
                ):
                    raise ProviderError(
                        ProviderErrorCategory.RESPONSE_INVALID, provider_id=resolved.provider_id,
                    )
            except ProviderError as exc:
                await self._finish(
                    attempt_id,
                    resolved,
                    outcome=self._outcome_for_error(exc.category),
                    error_category=exc.category.value,
                    provider_request_id=exc.provider_request_id,
                )
                raise
            except asyncio.CancelledError:
                await self._finish(
                    attempt_id,
                    resolved,
                    outcome="cancelled",
                    error_category=ProviderErrorCategory.CANCELLED.value,
                )
                raise
            except Exception:
                # Adapter exceptions must already be normalized. Never surface or chain raw SDK text.
                await self._finish(
                    attempt_id,
                    resolved,
                    outcome="unknown",
                    error_category=ProviderErrorCategory.UNKNOWN.value,
                )
                raise ProviderError(
                    ProviderErrorCategory.UNKNOWN, provider_id=resolved.provider_id,
                ) from None

            try:
                cost = self._cost(resolved, response)
            except CostOverflowError:
                # Preserve the successful provider outcome and usage; an unrepresentable cost is unknown.
                cost = None
            await self._finish(
                attempt_id,
                resolved,
                response=response,
                outcome="succeeded",
                cost_nano_units=cost,
            )
            return response
        finally:
            # SecretStr masks normal diagnostics; drop this local reference promptly.
            del credential

    async def test_provider(
        self,
        provider_id: str,
        *,
        attribution: UsageAttribution,
        timeout_seconds: float,
    ) -> ProviderHealth:
        """One ledgered connectivity probe through the provider's adapter; never generates text.

        Same safety sequence as :meth:`generate`: resolve (enabled provider, key configured,
        adapter registered), read the credential from the SecretStore, insert the ``started``
        ledger row (purpose ``provider_test``, no model), call the adapter exactly once, then
        record one terminal outcome. Usage and cost are always unavailable for a probe.
        """
        try:
            validate_timeout(timeout_seconds)
        except (TypeError, ValueError):
            raise ProviderError(ProviderErrorCategory.INVALID_REQUEST) from None
        if attribution.purpose != PROVIDER_TEST_PURPOSE:
            raise ProviderError(ProviderErrorCategory.INVALID_REQUEST, provider_id=provider_id)

        reference, adapter = await asyncio.to_thread(self._manager.resolve_provider_for_test, provider_id)

        async def call(credential: SecretStr) -> ProviderHealth:
            health = await adapter.test_connection(credential=credential, timeout_seconds=timeout_seconds)
            if not isinstance(health, ProviderHealth) or health.provider_id != provider_id:
                raise ProviderError(ProviderErrorCategory.RESPONSE_INVALID, provider_id=provider_id)
            return health

        return await self._ledgered_probe(
            provider_id, reference,
            lambda attempt_id: self._ledger.begin_provider_test(provider_id, attribution, attempt_id), call,
        )

    async def check_model(
        self,
        reference: ModelReference,
        *,
        attribution: UsageAttribution,
        timeout_seconds: float,
    ) -> ModelAvailability:
        """One ledgered model-metadata check through the provider's adapter; never generates text.

        Resolves the registered, enabled model of an enabled provider with a key (its current
        availability is irrelevant), then follows the probe sequence of :meth:`test_provider`
        with purpose ``model_check`` and the real model ID in the ledger. Adapters that cannot
        check from metadata are refused before any credential is read or request is sent.
        """
        try:
            validate_timeout(timeout_seconds)
        except (TypeError, ValueError):
            raise ProviderError(ProviderErrorCategory.INVALID_REQUEST) from None
        provider_id = reference.provider_id
        if attribution.purpose != MODEL_CHECK_PURPOSE:
            raise ProviderError(ProviderErrorCategory.INVALID_REQUEST, provider_id=provider_id)

        resolved, adapter = await asyncio.to_thread(self._manager.resolve_for_model_check, reference)
        if not isinstance(adapter, ModelAvailabilityChecker) or resolved.secret_reference is None:
            raise ProviderError(ProviderErrorCategory.CONFIGURATION, provider_id=provider_id)
        model = resolved.model

        async def call(credential: SecretStr) -> ModelAvailability:
            result = await adapter.check_model(model, credential=credential, timeout_seconds=timeout_seconds)
            if not isinstance(result, ModelAvailability) or result.model_id != model.reference.model_id:
                raise ProviderError(ProviderErrorCategory.RESPONSE_INVALID, provider_id=provider_id)
            return result

        return await self._ledgered_probe(
            provider_id, resolved.secret_reference,
            lambda attempt_id: self._ledger.begin_model_check(
                provider_id, model.reference.model_id, attribution, attempt_id),
            call,
        )

    async def _ledgered_probe(self, provider_id, secret_reference, begin, call):
        """Credential, then the ``started`` row, then exactly one adapter call and one terminal outcome.

        Shared by the metadata probes. Usage and cost are always unavailable (NULL).
        """
        try:
            secret_store = await asyncio.to_thread(self._get_secret_store)
            credential = await asyncio.to_thread(secret_store.get, secret_reference)
            if not isinstance(credential, SecretStr):
                raise TypeError("SecretStore returned an invalid credential value")
        except Exception:
            raise ProviderError(ProviderErrorCategory.CONFIGURATION, provider_id=provider_id) from None

        attempt_id = str(uuid4())
        try:
            await _run_owned_thread(begin, attempt_id)
        except DuplicateAttemptError:
            raise ProviderError(ProviderErrorCategory.INVALID_REQUEST, provider_id=provider_id) from None
        except asyncio.CancelledError:
            try:
                await _run_owned_thread(
                    self._ledger.finish_attempt, attempt_id, outcome="cancelled", error_category="cancelled",
                )
            except LedgerError:
                pass
            raise
        except LedgerError:
            raise GatewayAccountingError() from None

        try:
            try:
                result = await call(credential)
            except ProviderError as exc:
                await self._finish_probe(attempt_id, outcome=self._outcome_for_error(exc.category),
                                         error_category=exc.category.value,
                                         provider_request_id=exc.provider_request_id)
                raise
            except asyncio.CancelledError:
                await self._finish_probe(attempt_id, outcome="cancelled",
                                         error_category=ProviderErrorCategory.CANCELLED.value)
                raise
            except Exception:
                await self._finish_probe(attempt_id, outcome="unknown",
                                         error_category=ProviderErrorCategory.UNKNOWN.value)
                raise ProviderError(ProviderErrorCategory.UNKNOWN, provider_id=provider_id) from None
            await self._finish_probe(attempt_id, outcome="succeeded", provider_request_id=result.provider_request_id)
            return result
        finally:
            del credential

    async def _finish_probe(
        self, attempt_id: str, *, outcome: str, error_category: str | None = None,
        provider_request_id: str | None = None,
    ) -> None:
        try:
            await _run_owned_thread(
                self._ledger.finish_attempt, attempt_id, outcome=outcome, error_category=error_category,
                provider_request_id=provider_request_id, usage_source="unavailable", cost_source="unavailable",
            )
        except LedgerError:
            raise GatewayAccountingError() from None

    @staticmethod
    def _outcome_for_error(category: ProviderErrorCategory) -> str:
        if category is ProviderErrorCategory.CANCELLED:
            return "cancelled"
        if category is ProviderErrorCategory.TIMEOUT:
            return "timeout"
        if category is ProviderErrorCategory.UNKNOWN:
            return "unknown"
        return "failed"

    @staticmethod
    def _cost(resolved: ResolvedModel, response: GenerationResponse) -> int | None:
        if response.usage_source is not UsageSource.PROVIDER_REPORTED:
            return None
        price = resolved.price
        return calculate_cost_nano_units(
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
            cached_input_tokens=response.cached_input_tokens,
            input_price_nano_units_per_million=price.input_price_nano_units_per_million,
            output_price_nano_units_per_million=price.output_price_nano_units_per_million,
            cached_input_price_nano_units_per_million=price.cached_input_price_nano_units_per_million,
        )

    async def _finish(
        self,
        attempt_id: str,
        resolved: ResolvedModel,
        *,
        outcome: str,
        response: GenerationResponse | None = None,
        error_category: str | None = None,
        provider_request_id: str | None = None,
        cost_nano_units: int | None = None,
    ) -> None:
        reported = response is not None and response.usage_source is UsageSource.PROVIDER_REPORTED
        cost_known = cost_nano_units is not None
        try:
            await _run_owned_thread(
                self._ledger.finish_attempt,
                attempt_id,
                outcome=outcome,
                error_category=error_category,
                provider_request_id=provider_request_id or (response.provider_request_id if response else None),
                input_tokens=response.input_tokens if reported else None,
                output_tokens=response.output_tokens if reported else None,
                cached_input_tokens=response.cached_input_tokens if reported else None,
                usage_source="provider_reported" if reported else "unavailable",
                cost_nano_units=cost_nano_units,
                currency=resolved.price.currency if cost_known else None,
                cost_source="configured_price" if cost_known else "unavailable",
            )
        except LedgerError:
            raise GatewayAccountingError() from None


__all__ = ["GatewayAccountingError", "SQLAlchemyModelGateway"]
