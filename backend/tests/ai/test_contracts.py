from __future__ import annotations

import json
from uuid import uuid4

import pytest
from pydantic import ValidationError
from pydantic import SecretStr, TypeAdapter

from app.ai.contracts import (
    MAX_MESSAGES,
    MAX_PROMPT_BYTES,
    FinishReason,
    GenerationRequest,
    GenerationResponse,
    MessageRole,
    ModelCapabilities,
    ModelCapability,
    ModelInfo,
    ModelReference,
    PromptMessage,
    ProviderHealth,
    UnsupportedCapabilityError,
    UsageAttribution,
    UsageSource,
    validate_timeout,
)
from app.ai.errors import ProviderError, ProviderErrorCategory


def model_info(**overrides):
    values = {
        "reference": {"provider_id": "gemini", "model_id": "gemini-test"},
        "display_name": "Gemini test model",
        "capabilities": {"capabilities": ["text_generation"]},
        "context_window_tokens": 4096,
        "max_output_tokens": 1024,
    }
    values.update(overrides)
    return ModelInfo.model_validate_json(json.dumps(values))


def generation_request(**overrides):
    values = {
        "model": {"provider_id": "gemini", "model_id": "gemini-test"},
        "messages": [{"role": "user", "content": "Write a safe test prompt."}],
        "max_output_tokens": 256,
    }
    values.update(overrides)
    return GenerationRequest.model_validate_json(json.dumps(values))


def test_normalized_contracts_reject_unknown_fields():
    with pytest.raises(ValidationError):
        generation_request(api_key="secret-should-never-appear")
    with pytest.raises(ValidationError):
        ModelReference(provider_id="gemini", model_id="m", endpoint="https://attacker.test")


def test_validation_error_does_not_echo_secret_like_prompt_values():
    canary = "sk-or-v1-" + "secretcanary" * 3
    with pytest.raises(ValidationError) as raised:
        generation_request(messages=[{"role": "user", "content": canary, "unexpected": "no"}])
    assert canary not in str(raised.value)


@pytest.mark.parametrize("provider_id", ["Gemini", "../gemini", "", "bad provider"])
def test_provider_ids_are_canonical_and_bounded(provider_id):
    with pytest.raises(ValidationError):
        ModelReference(provider_id=provider_id, model_id="gemini-test")


@pytest.mark.parametrize("model_id", ["", "../secret", "https://attacker.test", "model with spaces"])
def test_model_ids_are_identifiers_not_arbitrary_urls(model_id):
    with pytest.raises(ValidationError):
        ModelReference(provider_id="gemini", model_id=model_id)


def test_request_requires_user_message_and_validates_input_bytes():
    with pytest.raises(ValidationError):
        generation_request(messages=[{"role": "system", "content": "System only."}])
    too_large = "x" * (MAX_PROMPT_BYTES + 1)
    with pytest.raises(ValidationError):
        generation_request(messages=[{"role": "user", "content": too_large}])
    # Each individual message is under its field limit; the aggregate UTF-8
    # budget must still be enforced separately.
    large_messages = [{"role": "user", "content": "x" * 30_000}] * 5
    assert len(large_messages[0]["content"].encode("utf-8")) < MAX_PROMPT_BYTES
    with pytest.raises(ValidationError, match="UTF-8 byte size"):
        generation_request(messages=large_messages)


def test_request_message_count_and_per_message_limit_are_enforced():
    with pytest.raises(ValidationError):
        generation_request(messages=[{"role": "user", "content": "x"}] * (MAX_MESSAGES + 1))
    with pytest.raises(ValidationError):
        PromptMessage(role=MessageRole.USER, content=" ")


@pytest.mark.parametrize("tokens", [0, -1, 131_073])
def test_request_token_limits_are_bounded(tokens):
    with pytest.raises(ValidationError):
        generation_request(max_output_tokens=tokens)


def test_model_capability_and_provider_model_identity_are_checked():
    request = generation_request()
    request.validate_for(model_info())
    with pytest.raises(ValueError, match="does not match"):
        request.validate_for(model_info(reference={"provider_id": "openrouter", "model_id": "other"}))
    text_only = model_info(capabilities={"capabilities": []})
    with pytest.raises(UnsupportedCapabilityError):
        request.validate_for(text_only)


def test_model_output_limit_must_fit_request():
    request = generation_request(max_output_tokens=2048)
    with pytest.raises(ValueError, match="exceed"):
        request.validate_for(model_info())


def test_model_metadata_rejects_impossible_context_limits():
    with pytest.raises(ValidationError, match="output limit"):
        model_info(context_window_tokens=128, max_output_tokens=256)


@pytest.mark.parametrize("timeout", [0, -0.1, 600.1])
def test_adapter_timeout_bounds(timeout):
    with pytest.raises(ValueError):
        validate_timeout(timeout)
    assert validate_timeout(30) == 30


def test_prompt_and_completion_are_hidden_from_repr_and_serialization():
    canary = "PRIVATE-PROMPT-CANARY-21"
    request = generation_request(messages=[{"role": "user", "content": canary}])
    result = GenerationResponse(text=canary, finish_reason=FinishReason.STOP)

    for rendered in (repr(request), repr(request.messages[0]), repr(result), str(request), str(result)):
        assert canary not in rendered
    assert canary not in request.model_dump_json()
    assert canary not in request.messages[0].model_dump_json()
    assert canary not in result.model_dump_json()
    # Application code can still explicitly consume typed content for generation/artifact writing.
    assert request.messages[0].content == canary
    assert result.text == canary


def test_missing_usage_is_unavailable_not_zero():
    result = GenerationResponse(text="ok")
    assert result.usage_source is UsageSource.UNAVAILABLE
    assert result.input_tokens is None and result.output_tokens is None
    with pytest.raises(ValidationError):
        GenerationResponse(text="ok", input_tokens=0, usage_source=UsageSource.UNAVAILABLE)
    with pytest.raises(ValidationError):
        GenerationResponse(text="ok", usage_source=UsageSource.PROVIDER_REPORTED)


def test_reported_usage_counts_are_nonnegative_and_consistent():
    result = GenerationResponse(
        text="ok", usage_source=UsageSource.PROVIDER_REPORTED,
        input_tokens=20, output_tokens=5, cached_input_tokens=10,
    )
    assert result.cached_input_tokens == 10
    with pytest.raises(ValidationError):
        GenerationResponse(text="ok", usage_source="provider_reported", input_tokens=-1)
    with pytest.raises(ValidationError):
        GenerationResponse(text="ok", usage_source="provider_reported", input_tokens=2,
                           cached_input_tokens=3)


def test_usage_attribution_requires_valid_identifiers_and_has_no_secret_field():
    attribution = UsageAttribution(
        purpose="script_draft", gateway_request_id=uuid4(), idempotency_key="attempt-1", job_id="job_123",
    )
    assert attribution.project_id is None
    with pytest.raises(ValidationError):
        UsageAttribution(purpose="script draft", gateway_request_id=uuid4(), idempotency_key="attempt-1")
    with pytest.raises(ValidationError):
        UsageAttribution(purpose="script_draft", gateway_request_id=uuid4(), idempotency_key="x", api_key="secret")


def test_provider_errors_only_expose_safe_taxonomy():
    error = ProviderError(
        ProviderErrorCategory.RATE_LIMITED, provider_id="gemini", provider_request_id="req-123",
        retryable=True, retry_after_seconds=3.5,
    )
    safe = error.safe_details()
    assert safe["category"] == "rate_limited" and safe["retry_after_seconds"] == 3.5
    assert "raw" not in str(error) and "credential" not in repr(error)
    with pytest.raises(ValueError):
        ProviderError(ProviderErrorCategory.AUTHENTICATION, retryable=True)
    with pytest.raises(ValueError):
        ProviderError(ProviderErrorCategory.CONNECTION, retry_after_seconds=5)
    with pytest.raises(ValueError):
        ProviderError(ProviderErrorCategory.RATE_LIMITED, retry_after_seconds=3601)
    with pytest.raises(ValueError) as invalid_id:
        ProviderError(ProviderErrorCategory.UNKNOWN, provider_request_id="private value: secret")
    assert "private value" not in str(invalid_id.value)
    with pytest.raises(ValueError) as invalid_category:
        ProviderError("private-provider-response-secret")
    assert "private-provider-response-secret" not in str(invalid_category.value)


def test_provider_health_is_a_strict_normalized_success_contract():
    health = ProviderHealth(provider_id="gemini", available=True, provider_request_id="probe-123")
    assert health.available
    with pytest.raises(ValidationError):
        ProviderHealth(provider_id="gemini", available=True, api_key="secret")


def test_provider_credential_type_masks_repr_and_json_serialization():
    canary = "provider-key-canary-8e31"
    credential = SecretStr(canary)
    encoded = TypeAdapter(SecretStr).dump_json(credential).decode()
    assert canary not in repr(credential)
    assert canary not in encoded
    assert encoded == '"**********"'
