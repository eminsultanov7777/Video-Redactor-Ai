"""Resolve enabled AI provider/model records and adapter bindings."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select

from app.ai.adapters.base import ProviderAdapter
from app.ai.contracts import ModelCapabilities, ModelCapability, ModelInfo, ModelReference
from app.ai.errors import ProviderError, ProviderErrorCategory
from app.ai.secrets import SecretReference
from app.db.engine import Database
from app.db.models import AIModel, AIProvider


@dataclass(frozen=True)
class PriceSnapshot:
    input_price_nano_units_per_million: int | None
    output_price_nano_units_per_million: int | None
    cached_input_price_nano_units_per_million: int | None
    currency: str | None
    effective_at: datetime | None
    source: str | None


@dataclass(frozen=True)
class ResolvedModel:
    provider_id: str
    model: ModelInfo
    enabled: bool
    availability: str
    secret_reference: SecretReference | None
    price: PriceSnapshot


def _configuration_error(provider_id: str | None = None) -> ProviderError:
    return ProviderError(ProviderErrorCategory.CONFIGURATION, provider_id=provider_id)


class ProviderManager:
    """Read-only registry resolution; adapters receive no database access."""

    def __init__(self, database: Database, adapters: dict[str, ProviderAdapter] | None = None) -> None:
        self._database = database
        self._adapters = dict(adapters or {})
        for provider_id, adapter in self._adapters.items():
            if provider_id != adapter.provider_id:
                raise ValueError("adapter registry key does not match its provider identifier")

    def _load(self, reference: ModelReference, *, require_available: bool = True) -> ResolvedModel:
        try:
            with self._database.read() as session:
                row = session.execute(
                    select(AIModel, AIProvider)
                    .join(AIProvider, AIProvider.id == AIModel.provider_id)
                    .where(AIModel.id == reference.model_id, AIProvider.id == reference.provider_id)
                ).one_or_none()
                if row is None:
                    raise _configuration_error(reference.provider_id)
                model_row, provider_row = row
                if not provider_row.enabled or not model_row.enabled:
                    raise _configuration_error(reference.provider_id)
                if require_available and model_row.availability != "available":
                    raise ProviderError(
                        ProviderErrorCategory.PROVIDER_UNAVAILABLE, provider_id=reference.provider_id,
                    )
                try:
                    raw_capabilities = json.loads(model_row.capabilities_json)
                    if not isinstance(raw_capabilities, list) or any(not isinstance(value, str) for value in raw_capabilities):
                        raise ValueError
                    capabilities = ModelCapabilities(
                        capabilities=frozenset(ModelCapability(value) for value in raw_capabilities)
                    )
                    model = ModelInfo(
                        reference=reference,
                        provider_model_id=model_row.provider_model_id,
                        display_name=model_row.display_name,
                        capabilities=capabilities,
                        context_window_tokens=model_row.context_limit,
                        max_output_tokens=model_row.max_output_tokens,
                    )
                    secret_reference = (
                        SecretReference(provider_id=provider_row.id, opaque_id=UUID(hex=provider_row.secret_ref))
                        if provider_row.secret_ref is not None else None
                    )
                except (ValueError, ValidationError, TypeError):
                    raise _configuration_error(reference.provider_id) from None
                return ResolvedModel(
                    provider_id=provider_row.id,
                    model=model,
                    enabled=bool(model_row.enabled and provider_row.enabled),
                    availability=model_row.availability,
                    secret_reference=secret_reference,
                    price=PriceSnapshot(
                        model_row.input_price_nano_units_per_million,
                        model_row.output_price_nano_units_per_million,
                        model_row.cached_input_price_nano_units_per_million,
                        model_row.price_currency,
                        model_row.price_effective_at,
                        model_row.price_source,
                    ),
                )
        except ProviderError:
            raise
        except Exception:
            # DB and JSON parsing errors are not allowed to leak details through the gateway.
            raise _configuration_error(reference.provider_id) from None

    @property
    def adapters(self) -> dict[str, ProviderAdapter]:
        """Registered adapters by provider ID (a copy)."""
        return dict(self._adapters)

    def resolve_provider_for_test(self, provider_id: str) -> tuple[SecretReference, ProviderAdapter]:
        """An enabled provider with a configured key and a registered adapter, for a connectivity
        probe. No model is involved; nothing is substituted."""
        adapter = self._adapters.get(provider_id)
        if adapter is None:
            raise _configuration_error()
        try:
            with self._database.read() as session:
                row = session.get(AIProvider, provider_id)
                if row is None or not row.enabled or row.secret_ref is None:
                    raise _configuration_error(provider_id)
                reference = SecretReference(provider_id=row.id, opaque_id=UUID(hex=row.secret_ref))
        except ProviderError:
            raise
        except Exception:
            raise _configuration_error(provider_id) from None
        return reference, adapter

    def resolve_for_model_check(self, reference: ModelReference) -> tuple[ResolvedModel, ProviderAdapter]:
        """An enabled, registered model of an enabled provider with a key, whatever its current
        availability (finding that out is the point of the check). Nothing is substituted."""
        resolved = self._load(reference, require_available=False)
        adapter = self._adapters.get(resolved.provider_id)
        if adapter is None or resolved.secret_reference is None:
            raise _configuration_error(resolved.provider_id)
        return resolved, adapter

    def resolve_model(self, reference: ModelReference) -> ModelInfo:
        """Resolve a usable, explicitly selected model; never apply a fallback."""
        return self._load(reference).model

    def resolve_for_generation(self, reference: ModelReference) -> tuple[ResolvedModel, ProviderAdapter]:
        resolved = self._load(reference)
        adapter = self._adapters.get(resolved.provider_id)
        if adapter is None:
            raise _configuration_error(resolved.provider_id)
        if resolved.secret_reference is None:
            raise _configuration_error(resolved.provider_id)
        return resolved, adapter
