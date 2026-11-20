"""Shared API/worker composition for the local AI gateway runtime."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from app.ai.adapters.base import ProviderAdapter
from app.ai.admin import AIAdmin
from app.ai.gateway import SQLAlchemyModelGateway
from app.ai.ledger import UsageLedger
from app.ai.manager import ProviderManager
from app.ai.ownership import (
    CredentialOwnership,
    CredentialOwnershipError,
    OwnershipRegistry,
    OwnershipStatus,
)
from app.ai.secrets import SecretStore, create_secret_store
from app.db.engine import Database


@dataclass(frozen=True)
class AIRuntime:
    manager: ProviderManager
    ledger: UsageLedger
    gateway: SQLAlchemyModelGateway
    #: Provider configuration, keys, default model and usage reads (shares the gateway's SecretStore).
    admin: AIAdmin
    #: Credential ownership of this data root; ``None`` only for test runtimes with an injected store.
    ownership: CredentialOwnership | None = None


def default_adapters() -> dict[str, ProviderAdapter]:
    """Built-in provider adapters (Gemini and OpenRouter). No network I/O on construction."""
    from app.ai.adapters.gemini import GeminiAdapter
    from app.ai.adapters.openrouter import OpenRouterAdapter

    adapters: tuple[ProviderAdapter, ...] = (GeminiAdapter(), OpenRouterAdapter())
    return {adapter.provider_id: adapter for adapter in adapters}


def create_ai_runtime(
    database: Database,
    *,
    adapters: Mapping[str, ProviderAdapter] | None = None,
    secret_store_factory: Callable[[], SecretStore] | None = None,
    data_root: Path | None = None,
    ownership_registry_factory: Callable[[], OwnershipRegistry] | None = None,
    secret_store_builder: Callable[..., SecretStore] = create_secret_store,
    standard_root: Path | None = None,
) -> AIRuntime:
    """Build the same provider-neutral runtime in the API and worker processes.

    No OS secret backend is created during composition. This keeps startup
    available when no provider is configured and fails closed only if a call
    actually needs a configured credential. ``adapters=None`` registers no
    adapter; the API and worker pass :func:`default_adapters` explicitly.
    Constructing adapters performs no network I/O; they are used only for an
    enabled provider/model with a configured key.

    Production passes ``data_root``: every SecretStore is then built from a verified
    ownership resolution (namespace and legacy access) and creation fails closed with
    :class:`CredentialOwnershipError` unless this data root owns its namespace. Tests
    may inject ``secret_store_factory`` instead, which bypasses ownership.
    """
    manager = ProviderManager(database, dict(adapters or {}))
    ledger = UsageLedger(database)
    ownership = None
    if data_root is not None:
        ownership = CredentialOwnership(database, data_root, ownership_registry_factory,
                                        standard_root=standard_root)
    if secret_store_factory is None:
        if ownership is None:
            raise ValueError("create_ai_runtime needs data_root (or an injected secret_store_factory)")
        resolver = ownership

        def secret_store_factory() -> SecretStore:
            access = resolver.resolve()
            if access.status is not OwnershipStatus.OWNED or access.namespace is None:
                raise CredentialOwnershipError()
            return secret_store_builder(access.namespace, legacy_access=access.legacy_access)
    gateway = SQLAlchemyModelGateway(manager, ledger, secret_store_factory=secret_store_factory)
    admin = AIAdmin(database, manager.adapters, gateway.secret_store, ownership=ownership,
                    reset_secret_store=gateway.reset_secret_store)
    return AIRuntime(manager=manager, ledger=ledger, gateway=gateway, admin=admin, ownership=ownership)


__all__ = ["AIRuntime", "create_ai_runtime", "default_adapters"]
