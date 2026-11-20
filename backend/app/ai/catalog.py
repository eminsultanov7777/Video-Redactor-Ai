"""Curated, explicitly maintained provider model metadata (spec §6).

This is application data, not a live catalog: it is never refreshed from a
provider and never changes a configured default. Entries list only facts
verified against the provider's official documentation on the date recorded,
with unknown values left as ``None``. **No prices are included**: prices are
user/configuration data with an explicit source (spec §8), never assumed here.

Nothing in this module writes to the database; seeding/registering models is a
deliberate configuration action (M2 Batch 6).
"""

from __future__ import annotations

from dataclasses import dataclass

from app.ai.contracts import ModelCapabilities, ModelCapability, ModelInfo, ModelReference


@dataclass(frozen=True)
class CuratedModel:
    provider_id: str
    #: Application-stable model ID (``ModelReference.model_id``).
    model_id: str
    #: Provider-native model code sent to the provider API.
    provider_model_id: str
    display_name: str
    context_window_tokens: int | None
    max_output_tokens: int | None
    #: ``False`` when the provider documents that a ``temperature`` value is ignored.
    temperature_supported: bool
    stability: str
    source_url: str
    verified_on: str
    #: ``"free"`` or ``"paid"`` as listed by the provider on ``verified_on``; ``None`` if not
    #: classified. Informational only: no price is stored, and free availability can change.
    pricing_tier: str | None = None

    def model_info(self) -> ModelInfo:
        return ModelInfo(
            reference=ModelReference(provider_id=self.provider_id, model_id=self.model_id),
            provider_model_id=self.provider_model_id,
            display_name=self.display_name,
            capabilities=ModelCapabilities(capabilities=frozenset({ModelCapability.TEXT_GENERATION})),
            context_window_tokens=self.context_window_tokens,
            max_output_tokens=self.max_output_tokens,
        )


#: Google Gemini (direct API). Only Stable models with text input/output are listed.
#: Deprecated models are excluded: Google documents that from 2026-12-01 requests to
#: ``gemini-2.5-pro`` and ``gemini-2.5-flash`` are automatically routed to other models,
#: which would be a silent model change. Preview models are excluded (they may be removed
#: with two weeks' notice).
GEMINI_MODELS: tuple[CuratedModel, ...] = (
    CuratedModel(
        provider_id="gemini",
        model_id="gemini-3.8-flash",
        provider_model_id="gemini-3.8-flash",
        display_name="Gemini 3.8 Flash",
        context_window_tokens=1_048_576,
        max_output_tokens=65_536,
        # "This field is no longer supported and is silently ignored on Gemini 3.6 Flash and newer models."
        temperature_supported=False,
        stability="stable",
        source_url="https://aistudio.google.com/docs/models/gemini-3.8-flash",
        verified_on="2026-11-20",
    ),
    CuratedModel(
        provider_id="gemini",
        model_id="gemini-3.5-flash-lite",
        provider_model_id="gemini-3.5-flash-lite",
        display_name="Gemini 3.5 Flash-Lite",
        context_window_tokens=1_048_576,
        max_output_tokens=65_536,
        temperature_supported=True,
        stability="stable",
        source_url="https://aistudio.google.com/docs/models/gemini-3.5-flash-lite",
        verified_on="2026-11-20",
    ),
)

#: OpenRouter. A small verified selection: one listed free model and one paid model. Limits the
#: model pages do not state stay ``None``. OpenRouter's routers (``openrouter/auto``,
#: ``openrouter/free``) are excluded because they pick the model themselves.
OPENROUTER_MODELS: tuple[CuratedModel, ...] = (
    CuratedModel(
        provider_id="openrouter",
        model_id="nvidia/nemotron-3-ultra-550b-a55b:free",
        provider_model_id="nvidia/nemotron-3-ultra-550b-a55b:free",
        display_name="NVIDIA Nemotron 3 Ultra (free)",
        context_window_tokens=None,  # listed as "1M"; exact value not stated
        max_output_tokens=None,
        temperature_supported=True,
        stability="listed",
        source_url="https://openrouter.ai/collections/free-models",
        verified_on="2026-11-20",
        pricing_tier="free",
    ),
    CuratedModel(
        provider_id="openrouter",
        model_id="openai/gpt-4o-mini",
        provider_model_id="openai/gpt-4o-mini",
        display_name="OpenAI GPT-4o mini (via OpenRouter)",
        context_window_tokens=None,
        max_output_tokens=None,
        temperature_supported=True,
        stability="listed",
        source_url="https://openrouter.ai/openai/gpt-4o-mini",
        verified_on="2026-11-20",
        pricing_tier="paid",
    ),
)

_GEMINI_BY_CODE = {model.provider_model_id: model for model in GEMINI_MODELS}


def curated_models(provider_id: str) -> tuple[CuratedModel, ...]:
    return tuple(model for model in (*GEMINI_MODELS, *OPENROUTER_MODELS) if model.provider_id == provider_id)


def gemini_temperature_supported(provider_model_id: str) -> bool:
    """Whether a temperature value is honoured. Models outside the curated list are not judged."""
    entry = _GEMINI_BY_CODE.get(provider_model_id)
    return True if entry is None else entry.temperature_supported


__all__ = ["CuratedModel", "GEMINI_MODELS", "OPENROUTER_MODELS", "curated_models", "gemini_temperature_supported"]
