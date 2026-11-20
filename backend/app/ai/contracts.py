"""Provider-neutral, secret-safe contracts for the AI gateway.

Prompt and completion text is intentionally excluded from model reprs and
serialization. Consumers and adapters should use the typed attributes directly
and explicitly choose when content is written to a user-approved artifact.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

MAX_MESSAGES = 64
MAX_MESSAGE_CHARACTERS = 32_000
MAX_PROMPT_BYTES = 128 * 1024
MAX_OUTPUT_TOKENS = 131_072
MAX_TIMEOUT_SECONDS = 600

ProviderId = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,63}$", max_length=64)]
ModelId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9._:/-]{0,127}$", max_length=128)]
SafeRequestId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._:-]{1,128}$", max_length=128)]


class StrictContract(BaseModel):
    """Shared boundary policy: immutable, strict, and hide submitted values in errors."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        hide_input_in_errors=True,
        validate_default=True,
    )


class ModelCapability(StrEnum):
    TEXT_GENERATION = "text_generation"


class UnsupportedCapabilityError(ValueError):
    """Raised when selected model metadata lacks a requested capability."""

    def __init__(self, capability: ModelCapability) -> None:
        self.capability = capability
        super().__init__(f"selected model does not support {capability.value}")


class MessageRole(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"


class UsageSource(StrEnum):
    PROVIDER_REPORTED = "provider_reported"
    UNAVAILABLE = "unavailable"


class FinishReason(StrEnum):
    STOP = "stop"
    MAX_TOKENS = "max_tokens"
    SAFETY = "safety"
    OTHER = "other"


class PromptMessage(StrictContract):
    role: MessageRole
    # Prompts can contain private information. Do not include them in repr(),
    # model_dump(), JSON serialization, or ordinary diagnostic output.
    content: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARACTERS, repr=False, exclude=True)

    @model_validator(mode="after")
    def non_blank(self) -> "PromptMessage":
        if not self.content.strip():
            raise ValueError("message content must not be blank")
        return self


class ModelReference(StrictContract):
    provider_id: ProviderId
    model_id: ModelId

    @model_validator(mode="after")
    def identifier_is_not_a_url_or_path_traversal(self) -> "ModelReference":
        if "://" in self.model_id or any(part == ".." for part in self.model_id.split("/")):
            raise ValueError("model_id must be a provider model identifier, not a URL or path")
        return self


class ModelCapabilities(StrictContract):
    capabilities: frozenset[ModelCapability]

    def require(self, capability: ModelCapability) -> None:
        """Raise a value-free error when the model lacks a requested capability."""
        if capability not in self.capabilities:
            raise UnsupportedCapabilityError(capability)


class ModelInfo(StrictContract):
    """Curated model metadata; unknown provider limits remain ``None``."""

    reference: ModelReference
    # Native model identifier required by provider adapters. The application ID
    # in ``reference`` remains stable and provider-neutral.
    provider_model_id: str | None = Field(default=None, min_length=1, max_length=256)
    display_name: str = Field(min_length=1, max_length=128)
    capabilities: ModelCapabilities
    context_window_tokens: int | None = Field(default=None, ge=1, le=MAX_OUTPUT_TOKENS * 16)
    max_output_tokens: int | None = Field(default=None, ge=1, le=MAX_OUTPUT_TOKENS)

    @model_validator(mode="after")
    def output_fits_context(self) -> "ModelInfo":
        if (self.context_window_tokens is not None and self.max_output_tokens is not None
                and self.max_output_tokens > self.context_window_tokens):
            raise ValueError("model output limit cannot exceed the context window")
        return self

    def require(self, capability: ModelCapability) -> None:
        self.capabilities.require(capability)


class GenerationRequest(StrictContract):
    model: ModelReference
    messages: tuple[PromptMessage, ...] = Field(min_length=1, max_length=MAX_MESSAGES, repr=False, exclude=True)
    max_output_tokens: int | None = Field(default=None, ge=1, le=MAX_OUTPUT_TOKENS)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)

    @model_validator(mode="after")
    def validate_messages(self) -> "GenerationRequest":
        if not any(message.role is MessageRole.USER for message in self.messages):
            raise ValueError("at least one user message is required")
        if sum(len(message.content.encode("utf-8")) for message in self.messages) > MAX_PROMPT_BYTES:
            raise ValueError("prompt exceeds the maximum UTF-8 byte size")
        return self

    def validate_for(self, model: ModelInfo) -> None:
        """Validate model identity, capability, and its declared output-token limit."""
        if model.reference != self.model:
            raise ValueError("request model does not match model metadata")
        model.require(ModelCapability.TEXT_GENERATION)
        if (self.max_output_tokens is not None and model.max_output_tokens is not None
                and self.max_output_tokens > model.max_output_tokens):
            raise ValueError("requested output tokens exceed the model limit")


class GenerationResponse(StrictContract):
    """Normalized completion. Output text is omitted from repr/serialization."""

    text: str = Field(min_length=1, max_length=1_000_000, repr=False, exclude=True)
    provider_request_id: SafeRequestId | None = None
    finish_reason: FinishReason = FinishReason.OTHER
    usage_source: UsageSource = UsageSource.UNAVAILABLE
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    cached_input_tokens: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def validate_usage(self) -> "GenerationResponse":
        counts = (self.input_tokens, self.output_tokens, self.cached_input_tokens)
        if self.usage_source is UsageSource.UNAVAILABLE and any(value is not None for value in counts):
            raise ValueError("unavailable usage must not contain token counts")
        if self.usage_source is UsageSource.PROVIDER_REPORTED and not any(value is not None for value in counts):
            raise ValueError("provider-reported usage requires at least one token count")
        if (self.cached_input_tokens is not None and self.input_tokens is not None
                and self.cached_input_tokens > self.input_tokens):
            raise ValueError("cached input tokens cannot exceed input tokens")
        return self


class ProviderHealth(StrictContract):
    """Normalized successful connection probe; failures use ``ProviderError``."""

    provider_id: ProviderId
    available: bool
    provider_request_id: SafeRequestId | None = None


class ModelAvailability(StrictContract):
    """A definite answer from provider model metadata; inconclusive checks raise ``ProviderError``.

    ``available`` is metadata-confirmed: the provider's metadata, read with this key, lists the
    model for text generation. It does not confirm that this key or project may generate, nor
    quota, free-tier eligibility or privacy tier; a generation request can still be refused.

    When ``available`` is false, ``reason`` says why: ``not_found`` (the provider explicitly
    reported the model as not found) or ``no_text_generation`` (the model exists in metadata
    but does not offer text generation). Both are stored as ``unavailable``.
    """

    model_id: ModelId
    available: bool
    reason: Literal["not_found", "no_text_generation"] | None = None
    provider_request_id: SafeRequestId | None = None

    @model_validator(mode="after")
    def reason_matches_availability(self) -> "ModelAvailability":
        if self.available != (self.reason is None):
            raise ValueError("an unavailable model needs a reason; an available model has none")
        return self


class UsageAttribution(StrictContract):
    purpose: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{0,63}$")]
    gateway_request_id: UUID
    idempotency_key: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    job_id: Annotated[str, StringConstraints(min_length=1, max_length=40)] | None = None
    project_id: Annotated[str, StringConstraints(min_length=1, max_length=40)] | None = None


def validate_timeout(timeout_seconds: float) -> float:
    """Validate a caller-supplied timeout before it reaches an adapter."""
    if not 0 < timeout_seconds <= MAX_TIMEOUT_SECONDS:
        raise ValueError(f"timeout must be greater than 0 and at most {MAX_TIMEOUT_SECONDS} seconds")
    return timeout_seconds
