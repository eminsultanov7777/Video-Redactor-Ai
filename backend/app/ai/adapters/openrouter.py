"""OpenRouter adapter (direct REST, non-streaming Chat Completions), text generation only.

Contract source: the official OpenRouter API reference (chat completions, errors,
limits/key, usage accounting, provider routing, model fallbacks, free variants) as
verified for M2 Batch 5; see ``docs/roadmap/M2_BATCH_5_OPENROUTER_IMPLEMENTATION_REPORT.md``.

Rules enforced here (same policy as the Gemini adapter):

* **Fixed endpoint** ``https://openrouter.ai/api/v1``; no configurable base URL or region
  host. Model IDs must be plain ``vendor/model[:variant]`` slugs; OpenRouter's own routers
  (``openrouter/*``, e.g. ``openrouter/auto`` or ``openrouter/free``) are refused because
  they choose the model themselves.
* **No silent model, provider or parameter change.** The request never carries a
  ``models`` fallback list or a ``route``. ``provider.allow_fallbacks`` is ``false``
  (OpenRouter otherwise falls back to other upstream providers by default) and
  ``provider.require_parameters`` is ``true`` (OpenRouter otherwise silently ignores
  parameters an upstream provider does not support). A response naming a different model
  than the one requested is rejected.
* **Privacy:** every request also sets ``provider.data_collection: "deny"`` and
  ``provider.zdr: true``, so only upstream providers that do not store/train on prompts and
  offer Zero Data Retention may serve it.
* **Credential only in ``Authorization: Bearer``**, never in the URL; no attribution or
  telemetry headers are sent.
* **One attempt:** no redirects, no retries, ``trust_env=False``, TLS verification, an
  overall deadline plus connect/read limits, streamed bodies with size caps.
* **No leaks:** failures are fixed-category :class:`ProviderError` raised ``from None``;
  provider error messages are never read into exceptions or logs. Errors returned inside
  an HTTP 200 body (documented by OpenRouter) are detected and classified.
* **Usage is reported, never invented.** ``usage.prompt_tokens`` / ``completion_tokens``
  / ``prompt_tokens_details.cached_tokens`` only. OpenRouter's own ``usage.cost`` is not
  used: the gateway contract carries token counts, and cost comes only from configured
  prices (unknown price -> NULL cost).
"""

from __future__ import annotations

import asyncio
import json
import math
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
from pydantic import SecretStr, ValidationError

from app.ai.contracts import (
    FinishReason,
    GenerationRequest,
    GenerationResponse,
    ModelInfo,
    ProviderHealth,
    UsageSource,
    validate_timeout,
)
from app.ai.errors import ProviderError, ProviderErrorCategory

PROVIDER_ID = "openrouter"
API_HOST = "openrouter.ai"
BASE_URL = f"https://{API_HOST}/api/v1"

#: ``vendor/model`` with an optional ``:variant`` (e.g. ``:free``); OpenRouter routers excluded.
MODEL_SLUG = re.compile(r"^(?!openrouter/)[a-z0-9][a-z0-9._-]{0,63}/[a-z0-9][a-z0-9._-]{0,95}(:[a-z0-9-]{1,32})?$")
REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")

MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_ERROR_BYTES = 64 * 1024
MAX_CONNECT_SECONDS = 10.0
MAX_RETRY_AFTER_SECONDS = 3600.0

#: Sent with every chat request. ``data_collection: "deny"`` excludes upstream providers that
#: store or train on user data; ``zdr: true`` restricts routing to Zero Data Retention endpoints.
#: If no allowed provider can serve the model, OpenRouter returns an error (no silent fallback).
PROVIDER_PREFERENCES = {
    "allow_fallbacks": False,
    "require_parameters": True,
    "data_collection": "deny",
    "zdr": True,
}

_FINISH_REASONS = {
    "stop": FinishReason.STOP,
    "length": FinishReason.MAX_TOKENS,
    "content_filter": FinishReason.SAFETY,
}


def _error(category: ProviderErrorCategory, *, request_id: str | None = None, retryable: bool = False,
           retry_after: float | None = None) -> ProviderError:
    return ProviderError(category, provider_id=PROVIDER_ID, provider_request_id=request_id, retryable=retryable,
                         retry_after_seconds=retry_after)


def _category_for_status(status: int, retry_after: float | None = None,
                         request_id: str | None = None) -> ProviderError:
    """Documented OpenRouter status codes -> safe categories. Retryable only when the request
    was documented as not accepted (rate limit, no available provider, overloaded)."""
    if 300 <= status < 400:
        return _error(ProviderErrorCategory.RESPONSE_INVALID, request_id=request_id)
    if status == 401:
        return _error(ProviderErrorCategory.AUTHENTICATION, request_id=request_id)
    if status in (402, 403):  # insufficient credits; permission, guardrail or moderation block
        return _error(ProviderErrorCategory.PERMISSION, request_id=request_id)
    if status == 404:
        return _error(ProviderErrorCategory.CONFIGURATION, request_id=request_id)
    if status in (408, 524):
        return _error(ProviderErrorCategory.TIMEOUT, request_id=request_id)
    if status == 429:
        return _error(ProviderErrorCategory.RATE_LIMITED, request_id=request_id, retryable=True,
                      retry_after=retry_after)
    if status in (503, 529):
        return _error(ProviderErrorCategory.PROVIDER_UNAVAILABLE, request_id=request_id, retryable=True)
    if status >= 500:
        return _error(ProviderErrorCategory.PROVIDER_UNAVAILABLE, request_id=request_id)  # e.g. 502: ambiguous
    if 400 <= status < 500:
        return _error(ProviderErrorCategory.INVALID_REQUEST, request_id=request_id)
    return _error(ProviderErrorCategory.UNKNOWN, request_id=request_id)


class OpenRouterAdapter:
    """Translate normalized gateway requests to one OpenRouter chat-completions call."""

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        # ``transport`` exists for network-free contract tests only.
        self._transport = transport

    @property
    def provider_id(self) -> str:
        return PROVIDER_ID

    def __repr__(self) -> str:
        return "OpenRouterAdapter()"

    # ------------------------------------------------------------------ public contract

    async def generate(
        self,
        request: GenerationRequest,
        model: ModelInfo,
        *,
        credential: SecretStr,
        timeout_seconds: float,
    ) -> GenerationResponse:
        timeout_seconds = self._timeout(timeout_seconds)
        slug = self._model_slug(model)
        body = self._request_body(request, slug)
        payload = await self._exchange("POST", f"{BASE_URL}/chat/completions", credential, timeout_seconds, body)
        return self._parse_generation(payload, slug)

    async def test_connection(self, *, credential: SecretStr, timeout_seconds: float) -> ProviderHealth:
        """Validate the key with ``GET /key`` (key metadata only; no generation)."""
        timeout_seconds = self._timeout(timeout_seconds)
        payload = await self._exchange("GET", f"{BASE_URL}/key", credential, timeout_seconds, None)
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
            raise _error(ProviderErrorCategory.RESPONSE_INVALID)
        return ProviderHealth(provider_id=PROVIDER_ID, available=True)

    # ------------------------------------------------------------------ request building

    @staticmethod
    def _timeout(timeout_seconds: float) -> float:
        try:
            return validate_timeout(timeout_seconds)
        except (TypeError, ValueError):
            raise _error(ProviderErrorCategory.INVALID_REQUEST) from None

    @staticmethod
    def _model_slug(model: ModelInfo) -> str:
        slug = model.provider_model_id
        if model.reference.provider_id != PROVIDER_ID or slug is None or not MODEL_SLUG.fullmatch(slug):
            raise _error(ProviderErrorCategory.CONFIGURATION)
        return slug

    @staticmethod
    def _request_body(request: GenerationRequest, slug: str) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": slug,
            "messages": [{"role": message.role.value, "content": message.content} for message in request.messages],
            "stream": False,
            # Never let OpenRouter swap the upstream provider or drop a parameter silently, and only
            # route to upstream providers that neither store nor train on the request (privacy).
            "provider": dict(PROVIDER_PREFERENCES),
        }
        if request.max_output_tokens is not None:
            body["max_completion_tokens"] = request.max_output_tokens
        if request.temperature is not None:
            body["temperature"] = request.temperature
        return body

    # ------------------------------------------------------------------ HTTP exchange

    def _client(self, timeout_seconds: float) -> httpx.AsyncClient:
        timeout = httpx.Timeout(timeout_seconds, connect=min(MAX_CONNECT_SECONDS, timeout_seconds))
        return httpx.AsyncClient(
            transport=self._transport,
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
            verify=True,
            headers={"accept": "application/json", "user-agent": "gta6-media-studio"},
        )

    async def _exchange(
        self, method: str, url: str, credential: SecretStr, timeout_seconds: float, body: dict[str, Any] | None,
    ) -> Any:
        try:
            key = credential.get_secret_value()
        except Exception:
            raise _error(ProviderErrorCategory.CONFIGURATION) from None
        if not key or any(ord(character) < 0x21 or ord(character) > 0x7E for character in key):
            raise _error(ProviderErrorCategory.CONFIGURATION)
        headers = {"authorization": f"Bearer {key}"}
        content = None
        if body is not None:
            headers["content-type"] = "application/json"
            content = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        try:
            async with asyncio.timeout(timeout_seconds):
                async with self._client(timeout_seconds) as client:
                    async with client.stream(method, url, headers=headers, content=content) as response:
                        return await self._handle(response)
        except ProviderError:
            raise
        except TimeoutError:  # overall deadline
            raise _error(ProviderErrorCategory.TIMEOUT) from None
        except (httpx.ConnectError, httpx.ConnectTimeout):
            raise _error(ProviderErrorCategory.CONNECTION, retryable=True) from None  # never sent
        except httpx.TimeoutException:
            raise _error(ProviderErrorCategory.TIMEOUT) from None
        except httpx.TransportError:
            raise _error(ProviderErrorCategory.CONNECTION) from None
        except (httpx.HTTPError, httpx.InvalidURL, httpx.CookieConflict, ValueError, TypeError):
            raise _error(ProviderErrorCategory.UNKNOWN) from None
        finally:
            del key, headers

    async def _handle(self, response: httpx.Response) -> Any:
        status = response.status_code
        if 200 <= status < 300:
            raw = await self._read(response, MAX_RESPONSE_BYTES)
            try:
                return json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                raise _error(ProviderErrorCategory.RESPONSE_INVALID) from None
        if not 300 <= status < 400:
            await self._drain(response)
        raise _category_for_status(status, self._retry_after(response.headers.get("retry-after")))

    @staticmethod
    async def _read(response: httpx.Response, limit: int) -> bytes:
        declared = response.headers.get("content-length")
        if declared is not None and declared.isdigit() and int(declared) > limit:
            raise _error(ProviderErrorCategory.RESPONSE_INVALID)
        chunks: list[bytes] = []
        size = 0
        async for chunk in response.aiter_bytes():
            size += len(chunk)
            if size > limit:
                raise _error(ProviderErrorCategory.RESPONSE_INVALID)
            chunks.append(chunk)
        return b"".join(chunks)

    async def _drain(self, response: httpx.Response) -> None:
        """Consume (bounded) and discard an error body; its text is never used."""
        try:
            await self._read(response, MAX_ERROR_BYTES)
        except ProviderError:
            pass

    @staticmethod
    def _retry_after(value: str | None) -> float | None:
        if not value:
            return None
        value = value.strip()
        if re.fullmatch(r"\d{1,6}", value):
            seconds = float(value)
        else:
            try:
                when = parsedate_to_datetime(value)
                if when.tzinfo is None:
                    return None
                seconds = (when - datetime.now(timezone.utc)).total_seconds()
            except (TypeError, ValueError, IndexError, OverflowError):
                return None
        if not math.isfinite(seconds) or seconds <= 0 or seconds > MAX_RETRY_AFTER_SECONDS:
            return None
        return seconds

    # ------------------------------------------------------------------ response parsing

    @staticmethod
    def _embedded_error(error: Any, request_id: str | None) -> ProviderError:
        """An error object inside a 200 body (or inside a choice): classify by its numeric code only."""
        code = error.get("code") if isinstance(error, dict) else None
        if isinstance(code, int) and not isinstance(code, bool) and 300 <= code < 600:
            return _category_for_status(code, request_id=request_id)
        return _error(ProviderErrorCategory.UNKNOWN, request_id=request_id)  # outcome unknown: may be billed

    def _parse_generation(self, payload: Any, slug: str) -> GenerationResponse:
        if not isinstance(payload, dict):
            raise _error(ProviderErrorCategory.RESPONSE_INVALID)
        request_id = payload.get("id")
        request_id = request_id if isinstance(request_id, str) and REQUEST_ID.fullmatch(request_id) else None
        if payload.get("error") is not None:
            raise self._embedded_error(payload["error"], request_id)

        served = payload.get("model")
        if served is not None and not self._same_model(served, slug):
            raise _error(ProviderErrorCategory.RESPONSE_INVALID, request_id=request_id)

        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise _error(ProviderErrorCategory.RESPONSE_INVALID, request_id=request_id)
        choice = choices[0]
        if choice.get("error") is not None:
            raise self._embedded_error(choice["error"], request_id)
        raw_reason = choice.get("finish_reason")
        if raw_reason == "error":
            raise _error(ProviderErrorCategory.UNKNOWN, request_id=request_id)
        finish = _FINISH_REASONS.get(raw_reason, FinishReason.OTHER) if isinstance(raw_reason, str) else FinishReason.OTHER

        message = choice.get("message")
        if not isinstance(message, dict):
            raise _error(ProviderErrorCategory.RESPONSE_INVALID, request_id=request_id)
        text = message.get("content")
        if text is None or text == "":
            category = (ProviderErrorCategory.INVALID_REQUEST if finish is FinishReason.SAFETY
                        else ProviderErrorCategory.RESPONSE_INVALID)
            raise _error(category, request_id=request_id)
        if not isinstance(text, str):
            raise _error(ProviderErrorCategory.RESPONSE_INVALID, request_id=request_id)

        usage = self._usage(payload.get("usage"), request_id)
        try:
            return GenerationResponse(text=text, provider_request_id=request_id, finish_reason=finish, **usage)
        except (ValidationError, ValueError, TypeError):
            raise _error(ProviderErrorCategory.RESPONSE_INVALID, request_id=request_id) from None

    @staticmethod
    def _same_model(served: Any, slug: str) -> bool:
        """The served model must be the requested slug, the same model without its ``:variant``,
        or that model with a dated/version suffix (``-2024-07-18``)."""
        if not isinstance(served, str):
            return False
        base = slug.split(":", 1)[0]
        return served in (slug, base) or served.startswith(base + "-")

    @staticmethod
    def _usage(usage: Any, request_id: str | None) -> dict[str, Any]:
        unavailable = {"usage_source": UsageSource.UNAVAILABLE}
        if usage is None:
            return unavailable
        if not isinstance(usage, dict):
            raise _error(ProviderErrorCategory.RESPONSE_INVALID, request_id=request_id)

        def count(container: Any, name: str) -> int | None:
            if not isinstance(container, dict):
                return None
            value = container.get(name)
            if value is None:
                return None
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise _error(ProviderErrorCategory.RESPONSE_INVALID, request_id=request_id)
            return value

        details = usage.get("prompt_tokens_details")
        if details is not None and not isinstance(details, dict):
            raise _error(ProviderErrorCategory.RESPONSE_INVALID, request_id=request_id)
        prompt = count(usage, "prompt_tokens")
        completion = count(usage, "completion_tokens")
        cached = count(details, "cached_tokens")
        if prompt is None and completion is None and cached is None:
            return unavailable
        if cached is not None and prompt is not None and cached > prompt:
            raise _error(ProviderErrorCategory.RESPONSE_INVALID, request_id=request_id)
        return {
            "usage_source": UsageSource.PROVIDER_REPORTED,
            "input_tokens": prompt,
            "output_tokens": completion,
            "cached_input_tokens": cached,
        }


__all__ = ["API_HOST", "OpenRouterAdapter", "PROVIDER_ID"]
