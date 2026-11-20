"""Provider adapter and gateway protocols; this module performs no I/O."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from pydantic import SecretStr

from app.ai.contracts import (
    GenerationRequest,
    GenerationResponse,
    ModelAvailability,
    ModelInfo,
    ModelReference,
    ProviderId,
    ProviderHealth,
    UsageAttribution,
    validate_timeout,
)


class ProviderAdapter(Protocol):
    """Translate normalized gateway contracts to one provider's API.

    Implementations must not log credentials, prompt/response bodies, provider
    headers or raw exception text. They must not retry unless a future caller
    policy explicitly requests a safe retry.
    """

    @property
    def provider_id(self) -> ProviderId: ...

    async def generate(
        self,
        request: GenerationRequest,
        model: ModelInfo,
        *,
        credential: SecretStr,
        timeout_seconds: float,
    ) -> GenerationResponse:
        """Perform exactly one provider attempt and normalize its result."""
        ...

    async def test_connection(
        self, *, credential: SecretStr, timeout_seconds: float
    ) -> ProviderHealth:
        """Test authentication/availability without generation when supported."""
        ...


@runtime_checkable
class ModelAvailabilityChecker(Protocol):
    """Optional adapter capability: check one model from provider metadata, without generation.

    Adapters that cannot decide availability without generating text do not implement it.
    """

    async def check_model(
        self, model: ModelInfo, *, credential: SecretStr, timeout_seconds: float,
    ) -> ModelAvailability:
        """Exactly one metadata request; a definite answer, or ``ProviderError`` if inconclusive."""
        ...


class ModelGateway(Protocol):
    """Provider-independent interface used by future application modules."""

    async def generate(
        self,
        request: GenerationRequest,
        *,
        attribution: UsageAttribution,
        timeout_seconds: float,
    ) -> GenerationResponse:
        """Generate from an explicit provider/model reference with accounting attribution."""
        ...

    def resolve_model(self, reference: ModelReference) -> ModelInfo:
        """Resolve configured metadata or fail; implementations never silently reroute."""
        ...

    async def test_provider(
        self,
        provider_id: ProviderId,
        *,
        attribution: UsageAttribution,
        timeout_seconds: float,
    ) -> ProviderHealth:
        """One ledgered, model-less connectivity probe (purpose ``provider_test``); no generation."""
        ...

    async def check_model(
        self,
        reference: ModelReference,
        *,
        attribution: UsageAttribution,
        timeout_seconds: float,
    ) -> ModelAvailability:
        """One ledgered model-metadata check (purpose ``model_check``); no generation."""
        ...


__all__ = ["ModelAvailabilityChecker", "ModelGateway", "ProviderAdapter", "validate_timeout"]
