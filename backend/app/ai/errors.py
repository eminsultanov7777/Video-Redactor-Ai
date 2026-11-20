"""Safe provider/gateway errors with no provider-controlled free-form text."""

from __future__ import annotations

from enum import StrEnum

from pydantic import TypeAdapter, ValidationError

from app.ai.contracts import ProviderId, SafeRequestId, UnsupportedCapabilityError


class ProviderErrorCategory(StrEnum):
    CONFIGURATION = "configuration"
    AUTHENTICATION = "authentication"
    PERMISSION = "permission"
    RATE_LIMITED = "rate_limited"
    TIMEOUT = "timeout"
    CONNECTION = "connection"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    INVALID_REQUEST = "invalid_request"
    RESPONSE_INVALID = "response_invalid"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


_PUBLIC_MESSAGES = {
    ProviderErrorCategory.CONFIGURATION: "The AI provider is not configured.",
    ProviderErrorCategory.AUTHENTICATION: "The AI provider rejected its credentials.",
    ProviderErrorCategory.PERMISSION: "The AI provider denied this operation.",
    ProviderErrorCategory.RATE_LIMITED: "The AI provider rate limit was reached.",
    ProviderErrorCategory.TIMEOUT: "The AI provider request timed out; its remote outcome may be unknown.",
    ProviderErrorCategory.CONNECTION: "The AI provider could not be reached.",
    ProviderErrorCategory.PROVIDER_UNAVAILABLE: "The AI provider is temporarily unavailable.",
    ProviderErrorCategory.INVALID_REQUEST: "The AI provider rejected the normalized request.",
    ProviderErrorCategory.RESPONSE_INVALID: "The AI provider returned an invalid response.",
    ProviderErrorCategory.CANCELLED: "The AI provider request was cancelled; remote processing may continue.",
    ProviderErrorCategory.UNKNOWN: "The AI provider request failed.",
}
_PROVIDER_ID_ADAPTER = TypeAdapter(ProviderId)
_REQUEST_ID_ADAPTER = TypeAdapter(SafeRequestId)


class ProviderError(Exception):
    """A bounded, safe-to-display provider failure.

    Raw response bodies, exception strings, prompts and credentials must never
    be constructor arguments. Callers map them to this fixed taxonomy and raise
    it ``from None`` so generic logs cannot expose an unsafe chained exception.
    """

    def __init__(
        self,
        category: ProviderErrorCategory,
        *,
        provider_id: ProviderId | None = None,
        provider_request_id: SafeRequestId | None = None,
        retryable: bool = False,
        retry_after_seconds: float | None = None,
    ) -> None:
        try:
            category = ProviderErrorCategory(category)
        except ValueError:
            raise ValueError("invalid provider error category") from None
        if provider_id is not None:
            try:
                provider_id = _PROVIDER_ID_ADAPTER.validate_python(provider_id)
            except ValidationError:
                raise ValueError("invalid provider identifier") from None
        if provider_request_id is not None:
            try:
                provider_request_id = _REQUEST_ID_ADAPTER.validate_python(provider_request_id)
            except ValidationError:
                raise ValueError("invalid provider request identifier") from None
        if retry_after_seconds is not None:
            if category is not ProviderErrorCategory.RATE_LIMITED:
                raise ValueError("retry-after is valid only for rate-limit errors")
            if not 0 < retry_after_seconds <= 3600:
                raise ValueError("retry-after must be greater than 0 and at most 3600 seconds")
        if retryable and category not in {
            ProviderErrorCategory.RATE_LIMITED,
            ProviderErrorCategory.CONNECTION,
            ProviderErrorCategory.PROVIDER_UNAVAILABLE,
        }:
            raise ValueError("this provider error category cannot be marked retryable")

        self.category = category
        self.provider_id = provider_id
        self.provider_request_id = provider_request_id
        self.retryable = retryable
        self.retry_after_seconds = retry_after_seconds
        super().__init__(_PUBLIC_MESSAGES[category])

    def __repr__(self) -> str:
        return (f"ProviderError(category={self.category.value!r}, provider_id={self.provider_id!r}, "
                f"retryable={self.retryable!r})")

    def safe_details(self) -> dict[str, str | bool | float | None]:
        """Return only bounded, normalized fields suitable for an API/job record."""
        return {
            "category": self.category.value,
            "message": str(self),
            "provider_id": self.provider_id,
            "provider_request_id": self.provider_request_id,
            "retryable": self.retryable,
            "retry_after_seconds": self.retry_after_seconds,
        }
