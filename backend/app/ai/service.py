"""Shared API/worker composition for the local AI gateway runtime."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from app.ai.adapters.base import ProviderAdapter
from app.ai.admin import AIAdmin
from app.ai.gateway import SQLAlchemyModelGateway
from app.ai.ledger import UsageLedger
from app.ai.manager import ProviderManager
from app.ai.credentials import credential_namespace
from app.ai.secrets import SecretStore, create_secret_store
from app.db.engine import Database


@dataclass(frozen=True)
class AIRuntime:
    manager: ProviderManager
    ledger: UsageLedger
    gateway: SQLAlchemyModelGateway
    #: Provider configuration, keys, default model and usage reads (shares the gateway's SecretStore).
    admin: AIAdmin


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
) -> AIRuntime:
    """Build the same provider-neutral runtime in the API and worker processes.

    No OS secret backend is created during composition. This keeps startup
    available when no provider is configured and fails closed only if a call
    actually needs a configured credential. ``adapters=None`` registers no
    adapter; the API and worker pass :func:`default_adapters` explicitly.
    Constructing adapters performs no network I/O; they are used only for an
    enabled provider/model with a configured key.
    """
    manager = ProviderManager(database, dict(adapters or {}))
    ledger = UsageLedger(database)
    if secret_store_factory is None:
        # Windows Credential Manager in this installation's namespace (read or created on first use).
        def secret_store_factory() -> SecretStore:
            return create_secret_store(credential_namespace(database))
    gateway = SQLAlchemyModelGateway(manager, ledger, secret_store_factory=secret_store_factory)
    admin = AIAdmin(database, manager.adapters, gateway.secret_store)
    return AIRuntime(manager=manager, ledger=ledger, gateway=gateway, admin=admin)


__all__ = ["AIRuntime", "create_ai_runtime", "default_adapters"]
