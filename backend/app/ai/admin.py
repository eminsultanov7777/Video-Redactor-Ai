"""AI provider administration for the local API (M2 Batch 6).

Configuration actions only: enable/disable a registered provider, register its
curated models, write or remove its API key, select the default model, and read
provider status and the usage ledger. Nothing here calls a provider; connection
tests run as ``ai.provider_test`` jobs in the worker.

Security rules enforced here:

* A credential value is accepted as :class:`~pydantic.SecretStr`, written to the
  OS SecretStore and never returned, logged, stored in SQLite or put in a job.
  SQLite holds only the opaque reference (32 lowercase hex characters).
* Every error raised to the API is an :class:`AdminError` with a fixed, safe
  message; SecretStore and database exception details are discarded.
* Curated models are registered with ``availability = "unknown"``: enabling a
  provider never claims that a model is available, never sets or changes the
  default model, and never modifies or deletes an existing model row.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import SecretStr
from sqlalchemy import case, func, select, update

from app.ai.adapters.base import ModelAvailabilityChecker, ProviderAdapter
from app.ai.catalog import CuratedModel, curated_models
from app.ai.contracts import ModelCapability
from app.ai.credentials import CredentialInventory, credential_inventory
from app.ai.ownership import (
    CredentialAccess,
    CredentialOwnership,
    CredentialOwnershipError,
    OwnershipActionError,
    OwnershipStatus,
)
from app.ai.secrets import (
    SecretCleanupPendingError,
    SecretCleanupState,
    SecretLifecycle,
    SecretNotFoundError,
    SecretReference,
    SecretReplacementError,
    SecretSizeError,
    SecretStore,
    SecretStoreError,
    SecretStoreUnavailableError,
)
from app.db.engine import Database
from app.db.models import AIDefault, AIModel, AIProvider, AIUsage, utc_now

log = logging.getLogger("studio.ai.admin")

PROVIDER_DISPLAY_NAMES = {"gemini": "Google Gemini", "openrouter": "OpenRouter"}


class AdminErrorKind(StrEnum):
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"
    INVALID = "invalid"
    UNAVAILABLE = "unavailable"
    INTERNAL = "internal"


class AdminError(Exception):
    """A safe administration failure: a kind (mapped to an HTTP status) and a fixed message."""

    def __init__(self, kind: AdminErrorKind, message: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message


def _not_found(what: str) -> AdminError:
    return AdminError(AdminErrorKind.NOT_FOUND, f"{what} not found")


_STORE_UNAVAILABLE = AdminError(AdminErrorKind.UNAVAILABLE, "the OS credential store is unavailable")
_OWNERSHIP_UNRESOLVED = AdminError(
    AdminErrorKind.CONFLICT,
    "AI credentials are locked: this installation's credential ownership is not resolved (see Stored credentials)",
)


def _store_error() -> AdminError:
    return AdminError(AdminErrorKind.INTERNAL, "the OS credential store operation failed")


@dataclass(frozen=True)
class ProviderStatus:
    id: str
    display_name: str
    enabled: bool
    key_configured: bool
    key_updated_at: datetime | None
    last_test_status: str | None
    last_tested_at: datetime | None
    last_test_error_code: str | None


@dataclass(frozen=True)
class KeyStatus:
    provider_id: str
    key_configured: bool
    key_updated_at: datetime | None


@dataclass(frozen=True)
class ModelStatus:
    id: str
    provider_id: str
    provider_model_id: str
    display_name: str
    #: Whether the model has a row in the registry (created when its provider is enabled).
    registered: bool
    curated: bool
    enabled: bool
    availability: str
    context_window_tokens: int | None
    max_output_tokens: int | None
    pricing_tier: str | None
    price_configured: bool
    is_default: bool
    #: When availability was last decided by a model check; ``None`` if never (or reset by a key change).
    last_validated_at: datetime | None = None
    #: Whether this provider's availability can be checked from metadata (no generation) at all.
    check_supported: bool = False


@dataclass(frozen=True)
class DefaultModel:
    model_id: str | None
    provider_id: str | None
    updated_at: datetime | None
    #: Provider and model enabled and availability "available" (metadata-confirmed): the gateway
    #: would attempt generation. The provider may still refuse it (access, quota, tier).
    usable: bool


@dataclass(frozen=True)
class UsageRow:
    id: str
    provider_id: str
    model_id: str | None
    purpose: str
    outcome: str
    error_category: str | None
    requested_at: datetime
    completed_at: datetime | None
    input_tokens: int | None
    output_tokens: int | None
    cached_input_tokens: int | None
    usage_source: str
    cost_nano_units: int | None
    currency: str | None
    cost_source: str
    job_id: str | None
    project_id: str | None


@dataclass(frozen=True)
class CostTotal:
    currency: str
    cost_nano_units: int
    attempts: int


@dataclass(frozen=True)
class UsageGroup:
    provider_id: str
    model_id: str | None
    attempts: int
    succeeded: int
    #: Sums over attempts whose provider reported the value; unknown counts are never treated as 0.
    input_tokens: int | None
    output_tokens: int | None
    attempts_with_unknown_usage: int
    #: One total per currency; currencies are never added together.
    costs: tuple[CostTotal, ...]
    attempts_with_unknown_cost: int


class AIAdmin:
    def __init__(
        self,
        database: Database,
        adapters: Mapping[str, ProviderAdapter],
        secret_store: Callable[[], SecretStore],
        *,
        ownership: CredentialOwnership | None = None,
        reset_secret_store: Callable[[], None] | None = None,
    ) -> None:
        self._database = database
        self._provider_ids = tuple(sorted(adapters))
        #: Providers whose adapter can check a model from metadata (no generation).
        self._checkable = frozenset(
            provider_id for provider_id, adapter in adapters.items() if isinstance(adapter, ModelAvailabilityChecker)
        )
        self._secret_store = secret_store
        #: ``None`` only in test runtimes with an injected store (treated as owned).
        self._ownership = ownership
        self._reset_secret_store = reset_secret_store

    # -- providers -------------------------------------------------------------------------

    def _require_registered(self, provider_id: str) -> None:
        if provider_id not in self._provider_ids:
            raise _not_found("provider")

    @staticmethod
    def _status(provider_id: str, row: AIProvider | None) -> ProviderStatus:
        return ProviderStatus(
            id=provider_id,
            display_name=PROVIDER_DISPLAY_NAMES.get(provider_id, provider_id),
            enabled=bool(row and row.enabled),
            key_configured=bool(row and row.secret_ref),
            key_updated_at=row.key_updated_at if row else None,
            last_test_status=row.last_test_status if row else None,
            last_tested_at=row.last_tested_at if row else None,
            last_test_error_code=row.last_test_error_code if row else None,
        )

    def list_providers(self) -> list[ProviderStatus]:
        with self._database.read() as session:
            rows = {row.id: row for row in session.scalars(select(AIProvider))}
        return [self._status(provider_id, rows.get(provider_id)) for provider_id in self._provider_ids]

    def get_provider(self, provider_id: str) -> ProviderStatus:
        self._require_registered(provider_id)
        with self._database.read() as session:
            return self._status(provider_id, session.get(AIProvider, provider_id))

    @staticmethod
    def _ensure_row(session, provider_id: str, *, enabled: bool = False) -> AIProvider:
        row = session.get(AIProvider, provider_id)
        if row is None:
            now = utc_now()
            row = AIProvider(id=provider_id, enabled=int(enabled), config_json="{}", created_at=now, updated_at=now)
            session.add(row)
            session.flush()
        return row

    @staticmethod
    def _register_curated(session, provider_id: str) -> None:
        """Insert curated models that have no row yet. Existing rows are left exactly as they are."""
        for model in curated_models(provider_id):
            if session.get(AIModel, model.model_id) is not None:
                continue
            session.add(AIModel(
                id=model.model_id, provider_id=provider_id, provider_model_id=model.provider_model_id,
                display_name=model.display_name, enabled=1, availability="unknown",
                capabilities_json=json.dumps([ModelCapability.TEXT_GENERATION.value]),
                context_limit=model.context_window_tokens, max_output_tokens=model.max_output_tokens,
                metadata_source="curated",
            ))
        session.flush()

    def set_provider_enabled(self, provider_id: str, enabled: bool) -> ProviderStatus:
        self._require_registered(provider_id)
        with self._database.write() as session:
            row = self._ensure_row(session, provider_id, enabled=enabled)
            row.enabled = int(enabled)
            row.updated_at = utc_now()
            if enabled:
                self._register_curated(session, provider_id)
            session.flush()
            return self._status(provider_id, row)

    def ensure_model_checkable(self, model_id: str) -> str:
        """Raise unless an availability check can be queued for this model; returns its provider."""
        with self._database.read() as session:
            model = session.get(AIModel, model_id)
            if model is None or model.provider_id not in self._provider_ids:
                raise _not_found("model")
            provider = session.get(AIProvider, model.provider_id)
            if model.provider_id not in self._checkable:
                raise AdminError(AdminErrorKind.CONFLICT,
                                 "availability checks are not supported for this provider yet")
            if provider is None or not provider.enabled:
                raise AdminError(AdminErrorKind.CONFLICT, "the model's provider is disabled")
            if not provider.secret_ref:
                raise AdminError(AdminErrorKind.CONFLICT, "provider has no API key configured")
            if not model.enabled:
                raise AdminError(AdminErrorKind.CONFLICT, "the model is disabled")
            return model.provider_id

    def ensure_testable(self, provider_id: str) -> None:
        """Raise unless a connection test can be queued: provider enabled with a key configured."""
        status = self.get_provider(provider_id)
        if not status.enabled:
            raise AdminError(AdminErrorKind.CONFLICT, "provider is disabled")
        if not status.key_configured:
            raise AdminError(AdminErrorKind.CONFLICT, "provider has no API key configured")

    # -- keys ------------------------------------------------------------------------------

    def _lifecycle(self) -> SecretLifecycle:
        try:
            return SecretLifecycle(self._secret_store())
        except CredentialOwnershipError:
            raise _OWNERSHIP_UNRESOLVED from None
        except SecretStoreUnavailableError:
            raise _STORE_UNAVAILABLE from None
        except Exception:
            raise _store_error() from None

    def _activate(self, provider_id: str, previous: str | None, new: SecretReference) -> bool:
        """Compare-and-set the stored reference; a changed key makes the last test result stale."""
        now = utc_now()
        with self._database.write() as session:
            self._ensure_row(session, provider_id)
            condition = (AIProvider.secret_ref.is_(None) if previous is None
                         else AIProvider.secret_ref == previous)
            result = session.execute(
                update(AIProvider).where(AIProvider.id == provider_id, condition).values(
                    secret_ref=new.opaque_id.hex, key_updated_at=now, updated_at=now,
                    last_test_status=None, last_tested_at=None, last_test_error_code=None,
                )
            )
            if result.rowcount == 1:
                self._reset_availability(session, provider_id)
            return result.rowcount == 1

    @staticmethod
    def _reset_availability(session, provider_id: str) -> None:
        """Availability was checked with the previous key; it no longer applies to a new or no key."""
        session.execute(
            update(AIModel).where(AIModel.provider_id == provider_id).values(
                availability="unknown", last_validated_at=None,
            )
        )

    def set_key(self, provider_id: str, value: SecretStr) -> KeyStatus:
        self._require_registered(provider_id)
        lifecycle = self._lifecycle()
        with self._database.read() as session:
            row = session.get(AIProvider, provider_id)
            previous = row.secret_ref if row is not None else None
        try:
            old_reference = (SecretReference(provider_id=provider_id, opaque_id=UUID(hex=previous))
                             if previous is not None else None)
            if old_reference is not None and lifecycle.contains(old_reference):
                lifecycle.replace(
                    old_reference, value,
                    activate_reference=lambda new: self._activate(provider_id, previous, new),
                )
            else:
                # No key yet, or the stored reference points at a credential that no longer exists.
                new_reference = lifecycle.create(provider_id, value)
                try:
                    activated = self._activate(provider_id, previous, new_reference)
                except Exception:
                    # Commit state is uncertain: keep the new credential rather than risk deleting
                    # the one the database may now reference.
                    log.warning("AI key activation had an uncertain outcome: state=activation_uncertain "
                                "provider=%s (see the credential report)", provider_id)
                    raise _store_error() from None
                if not activated:
                    try:
                        lifecycle.delete(new_reference)
                    except SecretStoreError:
                        log.warning("an unused AI credential could not be removed: state=declined_replacement "
                                    "provider=%s (see the credential report)", provider_id)
                    raise AdminError(AdminErrorKind.CONFLICT, "the key was changed concurrently; try again")
        except AdminError:
            raise
        except SecretCleanupPendingError as exc:
            if exc.state is not SecretCleanupState.OLD_CREDENTIAL:
                log.warning("AI key replacement needs cleanup: state=%s provider=%s (see the credential report)",
                            exc.state.value, provider_id)
                raise _store_error() from None
            # The new key is active; only the old credential could not be removed.
            log.warning("the previous AI credential could not be removed: state=old_credential provider=%s "
                        "(see the credential report)", provider_id)
        except SecretReplacementError:
            raise AdminError(AdminErrorKind.CONFLICT, "the key was changed concurrently; try again") from None
        except SecretSizeError:
            raise AdminError(AdminErrorKind.INVALID, "the API key is too long") from None
        except SecretStoreUnavailableError:
            raise _STORE_UNAVAILABLE from None
        except Exception:
            raise _store_error() from None
        return self.key_status(provider_id)

    def delete_key(self, provider_id: str) -> KeyStatus:
        """Remove the credential, then clear its reference. Idempotent."""
        self._require_registered(provider_id)
        with self._database.read() as session:
            row = session.get(AIProvider, provider_id)
            previous = row.secret_ref if row is not None else None
        if previous is None:
            return self.key_status(provider_id)
        lifecycle = self._lifecycle()
        try:
            lifecycle.delete(SecretReference(provider_id=provider_id, opaque_id=UUID(hex=previous)))
        except SecretNotFoundError:
            pass  # already gone; clearing the reference below completes the removal
        except SecretStoreUnavailableError:
            raise _STORE_UNAVAILABLE from None
        except Exception:
            raise _store_error() from None
        now = utc_now()
        with self._database.write() as session:
            session.execute(
                update(AIProvider).where(AIProvider.id == provider_id, AIProvider.secret_ref == previous).values(
                    secret_ref=None, key_updated_at=None, updated_at=now,
                    last_test_status=None, last_tested_at=None, last_test_error_code=None,
                )
            )
            self._reset_availability(session, provider_id)
        return self.key_status(provider_id)

    def key_status(self, provider_id: str) -> KeyStatus:
        status = self.get_provider(provider_id)
        return KeyStatus(provider_id, status.key_configured, status.key_updated_at)

    # -- credential inventory (Batch 8.4) --------------------------------------------------

    def credential_report(self) -> CredentialInventory:
        """Compare stored credentials with configured keys. Read-only; no reference or value is returned."""
        try:
            listing = self._secret_store().list_references()
        except CredentialOwnershipError:
            raise _OWNERSHIP_UNRESOLVED from None
        except SecretStoreUnavailableError:
            raise _STORE_UNAVAILABLE from None
        except Exception:
            raise _store_error() from None
        return credential_inventory(self._database, listing, self._provider_ids)

    def ensure_cleanable(self, provider_id: str) -> None:
        """Raise unless an explicit credential cleanup can be queued: registered provider, owned credentials."""
        self._require_registered(provider_id)
        if self._ownership is not None and self.credential_ownership().status is not OwnershipStatus.OWNED:
            raise _OWNERSHIP_UNRESOLVED

    # -- credential ownership (Batch 8.4 security remediation) ---------------------------

    def credential_ownership(self) -> CredentialAccess:
        """This data root's credential ownership (performs only the always-safe automatic claims)."""
        if self._ownership is None:
            return CredentialAccess(OwnershipStatus.OWNED, None, False, False, False, False, False, False, False,
                                    "This installation owns its AI credentials.")
        try:
            return self._ownership.resolve()
        except SecretStoreUnavailableError:
            raise _STORE_UNAVAILABLE from None
        except Exception:
            raise AdminError(AdminErrorKind.INTERNAL, "credential ownership could not be checked") from None

    def _ownership_action(self, action: str) -> CredentialAccess:
        if self._ownership is None:
            raise AdminError(AdminErrorKind.CONFLICT, "credential ownership is not managed in this configuration")
        try:
            result = getattr(self._ownership, action)()
        except OwnershipActionError as exc:
            raise AdminError(AdminErrorKind.CONFLICT, str(exc)) from None
        except SecretStoreUnavailableError:
            raise _STORE_UNAVAILABLE from None
        except Exception:
            raise AdminError(AdminErrorKind.INTERNAL, "credential ownership could not be updated") from None
        finally:
            if self._reset_secret_store is not None:
                self._reset_secret_store()
        log.info("AI credential ownership action %s: status=%s", action, result.status.value)
        return result

    def confirm_credential_ownership(self) -> CredentialAccess:
        return self._ownership_action("confirm_original")

    def register_independent_installation(self) -> CredentialAccess:
        return self._ownership_action("register_independent")

    def transfer_credential_ownership(self) -> CredentialAccess:
        return self._ownership_action("transfer")

    # -- models and default ----------------------------------------------------------------

    def list_models(self, provider_id: str | None = None) -> list[ModelStatus]:
        if provider_id is not None:
            self._require_registered(provider_id)
        providers = (provider_id,) if provider_id is not None else self._provider_ids
        with self._database.read() as session:
            rows = {row.id: row for row in session.scalars(
                select(AIModel).where(AIModel.provider_id.in_(providers)).order_by(AIModel.id))}
            default = session.get(AIDefault, 1)
        default_id = default.model_id if default is not None else None
        curated: dict[str, CuratedModel] = {
            model.model_id: model for pid in providers for model in curated_models(pid)
        }
        result: list[ModelStatus] = []
        for model_id in sorted(set(rows) | set(curated)):
            row, entry = rows.get(model_id), curated.get(model_id)
            if row is not None:
                result.append(ModelStatus(
                    id=row.id, provider_id=row.provider_id, provider_model_id=row.provider_model_id,
                    display_name=row.display_name, registered=True, curated=entry is not None,
                    enabled=bool(row.enabled), availability=row.availability,
                    context_window_tokens=row.context_limit, max_output_tokens=row.max_output_tokens,
                    pricing_tier=entry.pricing_tier if entry else None,
                    price_configured=row.price_currency is not None, is_default=row.id == default_id,
                    last_validated_at=row.last_validated_at, check_supported=row.provider_id in self._checkable,
                ))
            elif entry is not None:
                result.append(ModelStatus(
                    id=entry.model_id, provider_id=entry.provider_id, provider_model_id=entry.provider_model_id,
                    display_name=entry.display_name, registered=False, curated=True, enabled=False,
                    availability="unknown", context_window_tokens=entry.context_window_tokens,
                    max_output_tokens=entry.max_output_tokens, pricing_tier=entry.pricing_tier,
                    price_configured=False, is_default=False, check_supported=entry.provider_id in self._checkable,
                ))
        return result

    def get_default(self) -> DefaultModel:
        with self._database.read() as session:
            default = session.get(AIDefault, 1)
            if default is None:
                return DefaultModel(None, None, None, usable=False)
            model = session.get(AIModel, default.model_id)
            provider = session.get(AIProvider, model.provider_id) if model is not None else None
            usable = bool(model is not None and provider is not None and model.enabled and provider.enabled
                          and model.availability == "available" and provider.id in self._provider_ids)
            return DefaultModel(default.model_id, model.provider_id if model else None, default.updated_at, usable)

    def set_default(self, model_id: str) -> DefaultModel:
        with self._database.write() as session:
            model = session.get(AIModel, model_id)
            if model is None or model.provider_id not in self._provider_ids:
                raise _not_found("model")
            provider = session.get(AIProvider, model.provider_id)
            if provider is None or not provider.enabled:
                raise AdminError(AdminErrorKind.CONFLICT, "the model's provider is disabled")
            if not model.enabled:
                raise AdminError(AdminErrorKind.CONFLICT, "the model is disabled")
            try:
                capabilities = json.loads(model.capabilities_json)
            except ValueError:
                capabilities = []
            if not isinstance(capabilities, list) or ModelCapability.TEXT_GENERATION.value not in capabilities:
                raise AdminError(AdminErrorKind.CONFLICT, "the model does not support text generation")
            now = utc_now()
            default = session.get(AIDefault, 1)
            if default is None:
                session.add(AIDefault(singleton_id=1, model_id=model_id, updated_at=now))
            else:
                default.model_id, default.updated_at = model_id, now
        return self.get_default()

    # -- usage -----------------------------------------------------------------------------

    def list_usage(
        self, *, provider_id: str | None = None, model_id: str | None = None, purpose: str | None = None,
        outcome: str | None = None, limit: int = 50, before: tuple[datetime, str] | None = None,
    ) -> list[UsageRow]:
        """Newest first; ``before`` is the ``(requested_at, id)`` of the last row of the previous page."""
        query = select(AIUsage)
        if provider_id is not None:
            query = query.where(AIUsage.provider_id == provider_id)
        if model_id is not None:
            query = query.where(AIUsage.model_id == model_id)
        if purpose is not None:
            query = query.where(AIUsage.purpose == purpose)
        if outcome is not None:
            query = query.where(AIUsage.outcome == outcome)
        if before is not None:
            at, row_id = before
            query = query.where((AIUsage.requested_at < at) | ((AIUsage.requested_at == at) & (AIUsage.id < row_id)))
        query = query.order_by(AIUsage.requested_at.desc(), AIUsage.id.desc()).limit(limit)
        with self._database.read() as session:
            return [UsageRow(
                id=row.id, provider_id=row.provider_id, model_id=row.model_id, purpose=row.purpose,
                outcome=row.outcome, error_category=row.error_category, requested_at=row.requested_at,
                completed_at=row.completed_at, input_tokens=row.input_tokens, output_tokens=row.output_tokens,
                cached_input_tokens=row.cached_input_tokens, usage_source=row.usage_source,
                cost_nano_units=row.cost_nano_units, currency=row.currency, cost_source=row.cost_source,
                job_id=row.job_id, project_id=row.project_id,
            ) for row in session.scalars(query)]

    def usage_summary(self, *, since: datetime | None = None, until: datetime | None = None) -> list[UsageGroup]:
        """Totals per provider and model. Unknown usage and cost are counted, never summed as zero."""
        filters = []
        if since is not None:
            filters.append(AIUsage.requested_at >= since)
        if until is not None:
            filters.append(AIUsage.requested_at < until)
        groups = (AIUsage.provider_id, AIUsage.model_id)
        totals = (
            select(
                *groups,
                func.count(),
                func.sum(case((AIUsage.outcome == "succeeded", 1), else_=0)),
                func.sum(AIUsage.input_tokens),
                func.sum(AIUsage.output_tokens),
                func.sum(case(((AIUsage.input_tokens.is_(None)) | (AIUsage.output_tokens.is_(None)), 1), else_=0)),
                func.sum(case((AIUsage.cost_nano_units.is_(None), 1), else_=0)),
            ).where(*filters).group_by(*groups)
        )
        costs = (
            select(*groups, AIUsage.currency, func.sum(AIUsage.cost_nano_units), func.count())
            .where(*filters, AIUsage.cost_nano_units.is_not(None), AIUsage.currency.is_not(None))
            .group_by(*groups, AIUsage.currency)
        )
        with self._database.read() as session:
            cost_rows: dict[tuple[str, str | None], list[CostTotal]] = {}
            for provider, model, currency, amount, count in session.execute(costs):
                cost_rows.setdefault((provider, model), []).append(CostTotal(currency, int(amount), int(count)))
            result = []
            for provider, model, attempts, succeeded, inp, out, unknown_usage, unknown_cost in session.execute(totals):
                result.append(UsageGroup(
                    provider_id=provider, model_id=model, attempts=int(attempts), succeeded=int(succeeded or 0),
                    input_tokens=int(inp) if inp is not None else None,
                    output_tokens=int(out) if out is not None else None,
                    attempts_with_unknown_usage=int(unknown_usage or 0),
                    costs=tuple(sorted(cost_rows.get((provider, model), ()), key=lambda c: c.currency)),
                    attempts_with_unknown_cost=int(unknown_cost or 0),
                ))
        result.sort(key=lambda group: (group.provider_id, group.model_id or ""))
        return result


__all__ = [
    "AIAdmin", "AdminError", "AdminErrorKind", "CostTotal", "DefaultModel", "KeyStatus", "ModelStatus",
    "ProviderStatus", "UsageGroup", "UsageRow",
]
