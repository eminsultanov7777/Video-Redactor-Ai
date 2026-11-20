"""Google Gemini adapter (direct REST, ``generateContent``), text generation only.

Contract source: the official Gemini API reference (``models.generateContent``,
``models.list``, usage metadata, finish reasons) as verified for M2 Batch 5; see
``docs/roadmap/M2_BATCH_5_GEMINI_IMPLEMENTATION_REPORT.md``.

Security and reliability rules enforced here:

* **Fixed endpoint.** Requests go only to ``https://generativelanguage.googleapis.com``
  under ``/v1beta``; the model segment must be a plain Gemini model code. There is no
  configurable base URL (no SSRF / credential-forwarding path).
* **Credential in a header, never in the URL.** The key is sent as ``x-goog-api-key``
  (documented for this host). Query-string keys are avoided because URLs end up in
  logs and diagnostics.
* **One attempt.** No retries, no redirects (a 3xx is an error and is never followed,
  so the key is never re-sent to another location), no proxy/netrc environment
  (``trust_env=False``), TLS verification on.
* **Bounded.** Connect/read/write/pool timeouts plus an overall deadline; response
  bodies are read incrementally and capped; error bodies are parsed only for a few
  fixed enum tokens, never surfaced.
* **No leaks.** Every failure is a :class:`ProviderError` with a fixed category, raised
  ``from None``. No logging here; no prompt, completion, header, URL or body text ever
  reaches an exception or log. Cancellation propagates after the HTTP stream is closed.
* **Usage is reported, never invented.** Token counts come only from
  ``usageMetadata``; missing usage stays unavailable (``None``), never zero.
* **No silent model change.** The response's ``modelVersion`` must belong to the
  requested model; a substituted model is rejected.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
from collections.abc import Mapping
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone
from typing import Any

import httpx
from pydantic import SecretStr, ValidationError

from app.ai.catalog import gemini_temperature_supported
from app.ai.contracts import (
    FinishReason,
    GenerationRequest,
    GenerationResponse,
    MessageRole,
    ModelAvailability,
    ModelInfo,
    ProviderHealth,
    UsageSource,
    validate_timeout,
)
from app.ai.errors import ProviderError, ProviderErrorCategory

PROVIDER_ID = "gemini"
API_HOST = "generativelanguage.googleapis.com"
BASE_URL = f"https://{API_HOST}"
API_VERSION = "v1beta"
API_KEY_HEADER = "x-goog-api-key"

#: Gemini model codes such as ``gemini-3.8-flash``: no slashes, scheme, query or path tricks.
MODEL_CODE = re.compile(r"^[a-z0-9][a-z0-9.-]{0,95}$")
REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")

MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_ERROR_BYTES = 64 * 1024
MAX_CONNECT_SECONDS = 10.0
MAX_RETRY_AFTER_SECONDS = 3600.0

_FINISH_REASONS = {
    "STOP": FinishReason.STOP,
    "MAX_TOKENS": FinishReason.MAX_TOKENS,
    "CONTINUATION": FinishReason.MAX_TOKENS,
    "SAFETY": FinishReason.SAFETY,
    "RECITATION": FinishReason.SAFETY,
    "BLOCKLIST": FinishReason.SAFETY,
    "PROHIBITED_CONTENT": FinishReason.SAFETY,
    "SPII": FinishReason.SAFETY,
    "IMAGE_SAFETY": FinishReason.SAFETY,
    "IMAGE_PROHIBITED_CONTENT": FinishReason.SAFETY,
    "IMAGE_RECITATION": FinishReason.SAFETY,
}
_AUTH_TOKENS = {"UNAUTHENTICATED", "API_KEY_INVALID", "API_KEY_EXPIRED", "authentication"}
#: Only an explicit model-not-found token makes a 404 a definite "unavailable" (M2 Batch 8.2 audit,
#: finding M2). Google documents ``model_not_found`` separately from the generic ``not_found``
#: ("verify the resource path"); a generic, ambiguous, malformed or empty 404 body is inconclusive.
_MODEL_NOT_FOUND_TOKENS = {"model_not_found", "MODEL_NOT_FOUND"}


def _error(category: ProviderErrorCategory, *, request_id: str | None = None, retryable: bool = False,
           retry_after: float | None = None) -> ProviderError:
    return ProviderError(category, provider_id=PROVIDER_ID, provider_request_id=request_id, retryable=retryable,
                         retry_after_seconds=retry_after)


class _BodyTooLarge(Exception):
    pass


class GeminiAdapter:
    """Translate normalized gateway requests to one Gemini ``generateContent`` call."""

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        # ``transport`` exists for network-free contract tests; production uses httpx's default
        # TLS-verifying transport (which performs no retries).
        self._transport = transport

    @property
    def provider_id(self) -> str:
        return PROVIDER_ID

    def __repr__(self) -> str:
        return "GeminiAdapter()"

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
        model_code = self._model_code(model)
        if request.temperature is not None and not gemini_temperature_supported(model_code):
            # The provider documents that temperature is silently ignored on these models;
            # refuse instead of pretending the setting was applied.
            raise _error(ProviderErrorCategory.INVALID_REQUEST)
        body = self._request_body(request)
        url = f"{BASE_URL}/{API_VERSION}/models/{model_code}:generateContent"
        status, headers, payload = await self._exchange("POST", url, credential, timeout_seconds, body)
        return self._parse_generation(payload, model_code)

    async def test_connection(self, *, credential: SecretStr, timeout_seconds: float) -> ProviderHealth:
        """Authenticate with the read-only ``models.list`` metadata call; no generation."""
        timeout_seconds = self._timeout(timeout_seconds)
        url = f"{BASE_URL}/{API_VERSION}/models?pageSize=1"
        _status, _headers, payload = await self._exchange("GET", url, credential, timeout_seconds, None)
        if not isinstance(payload, dict) or not isinstance(payload.get("models", []), list):
            raise _error(ProviderErrorCategory.RESPONSE_INVALID)
        return ProviderHealth(provider_id=PROVIDER_ID, available=True)

    async def check_model(self, model: ModelInfo, *, credential: SecretStr, timeout_seconds: float) -> ModelAvailability:
        """Read one model's metadata with ``models.get``; no prompt, no generation.

        ``available`` only if Google returns the model (``name`` is ``models/{code}``, optionally
        with a version suffix) and lists ``generateContent`` among its supported methods. This is
        **metadata-confirmed** availability: it does not prove that this key or project may
        generate, nor quota or tier. ``unavailable`` with reason ``no_text_generation`` when the
        model is returned without ``generateContent``, or with reason ``not_found`` only for a 404
        whose error body carries an explicit model-not-found code; a generic or unrecognised 404 and every other failure are
        inconclusive and raise :class:`ProviderError`. Curated limits are never rewritten.
        """
        timeout_seconds = self._timeout(timeout_seconds)
        code = self._model_code(model)
        url = f"{BASE_URL}/{API_VERSION}/models/{code}"
        status, _headers, payload = await self._exchange(
            "GET", url, credential, timeout_seconds, None, not_found_is_answer=True,
        )
        model_id = model.reference.model_id
        if status == 404:
            return ModelAvailability(model_id=model_id, available=False, reason="not_found")
        if not isinstance(payload, dict):
            raise _error(ProviderErrorCategory.RESPONSE_INVALID)
        name = payload.get("name")
        methods = payload.get("supportedGenerationMethods")
        if not isinstance(name, str) or not (name == f"models/{code}" or name.startswith(f"models/{code}-")):
            raise _error(ProviderErrorCategory.RESPONSE_INVALID)  # not the model we asked about
        if not isinstance(methods, list) or any(not isinstance(method, str) for method in methods):
            raise _error(ProviderErrorCategory.RESPONSE_INVALID)
        if "generateContent" not in methods:
            # The model exists, but its metadata does not offer text generation.
            return ModelAvailability(model_id=model_id, available=False, reason="no_text_generation")
        return ModelAvailability(model_id=model_id, available=True)

    # ------------------------------------------------------------------ request building

    @staticmethod
    def _timeout(timeout_seconds: float) -> float:
        try:
            return validate_timeout(timeout_seconds)
        except (TypeError, ValueError):
            raise _error(ProviderErrorCategory.INVALID_REQUEST) from None

    @staticmethod
    def _model_code(model: ModelInfo) -> str:
        code = model.provider_model_id
        if model.reference.provider_id != PROVIDER_ID or code is None or not MODEL_CODE.fullmatch(code):
            raise _error(ProviderErrorCategory.CONFIGURATION)
        return code

    @staticmethod
    def _request_body(request: GenerationRequest) -> dict[str, Any]:
        system_parts: list[dict[str, str]] = []
        contents: list[dict[str, Any]] = []
        for message in request.messages:
            if message.role is MessageRole.SYSTEM:
                system_parts.append({"text": message.content})
                continue
            role = "user" if message.role is MessageRole.USER else "model"
            contents.append({"role": role, "parts": [{"text": message.content}]})
        body: dict[str, Any] = {"contents": contents}
        if system_parts:
            body["systemInstruction"] = {"parts": system_parts}
        config: dict[str, Any] = {}
        if request.max_output_tokens is not None:
            config["maxOutputTokens"] = request.max_output_tokens
        if request.temperature is not None:
            config["temperature"] = request.temperature
        if config:
            body["generationConfig"] = config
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
        *, not_found_is_answer: bool = False,
    ) -> tuple[int, httpx.Headers, Any]:
        try:
            key = credential.get_secret_value()
        except Exception:
            raise _error(ProviderErrorCategory.CONFIGURATION) from None
        if not key or any(ord(character) < 0x21 or ord(character) > 0x7E for character in key):
            raise _error(ProviderErrorCategory.CONFIGURATION)
        headers = {API_KEY_HEADER: key}
        content = None
        if body is not None:
            headers["content-type"] = "application/json"
            content = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        try:
            async with asyncio.timeout(timeout_seconds):
                async with self._client(timeout_seconds) as client:
                    async with client.stream(method, url, headers=headers, content=content) as response:
                        return await self._handle(response, not_found_is_answer)
        except ProviderError:
            raise
        except TimeoutError:  # overall deadline
            raise _error(ProviderErrorCategory.TIMEOUT) from None
        except (httpx.ConnectError, httpx.ConnectTimeout):
            # The request was never sent: safe for a caller policy to retry.
            raise _error(ProviderErrorCategory.CONNECTION, retryable=True) from None
        except httpx.TimeoutException:
            raise _error(ProviderErrorCategory.TIMEOUT) from None
        except httpx.TransportError:
            raise _error(ProviderErrorCategory.CONNECTION) from None
        except (httpx.HTTPError, httpx.InvalidURL, httpx.CookieConflict, ValueError, TypeError):
            raise _error(ProviderErrorCategory.UNKNOWN) from None
        finally:
            del key, headers

    async def _handle(
        self, response: httpx.Response, not_found_is_answer: bool = False,
    ) -> tuple[int, httpx.Headers, Any]:
        status = response.status_code
        if status == 404 and not_found_is_answer:
            # Bounded read of fixed enum-like tokens only; the error text is never used or surfaced.
            if await self._error_tokens(response) & _MODEL_NOT_FOUND_TOKENS:
                return status, response.headers, None
            # Generic not_found (path, API version, resource) or an unrecognised body: inconclusive.
            raise _error(ProviderErrorCategory.CONFIGURATION)
        if 200 <= status < 300:
            raw = await self._read(response, MAX_RESPONSE_BYTES)
            try:
                payload = json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                raise _error(ProviderErrorCategory.RESPONSE_INVALID) from None
            return status, response.headers, payload
        raise await self._status_error(response)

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

    async def _status_error(self, response: httpx.Response) -> ProviderError:
        status = response.status_code
        if 300 <= status < 400:
            return _error(ProviderErrorCategory.RESPONSE_INVALID)  # redirects are never followed
        tokens = await self._error_tokens(response)
        if status == 401 or (status == 400 and tokens & _AUTH_TOKENS):
            return _error(ProviderErrorCategory.AUTHENTICATION)
        if status in (402, 403):
            return _error(ProviderErrorCategory.PERMISSION)
        if status == 404:
            return _error(ProviderErrorCategory.CONFIGURATION)  # unknown or unavailable model code
        if status == 429:
            return _error(ProviderErrorCategory.RATE_LIMITED, retryable=True,
                          retry_after=self._retry_after(response.headers.get("retry-after")))
        if status == 503:
            return _error(ProviderErrorCategory.PROVIDER_UNAVAILABLE, retryable=True)
        if status == 504:
            return _error(ProviderErrorCategory.TIMEOUT)  # the provider may have processed the request
        if status >= 500:
            return _error(ProviderErrorCategory.PROVIDER_UNAVAILABLE)  # ambiguous: not marked retryable
        if 400 <= status < 500:
            return _error(ProviderErrorCategory.INVALID_REQUEST)
        return _error(ProviderErrorCategory.UNKNOWN)

    async def _error_tokens(self, response: httpx.Response) -> set[str]:
        """Only fixed enum-like tokens from the error body; the text itself is never used."""
        try:
            payload = json.loads(await self._read(response, MAX_ERROR_BYTES))
        except Exception:
            return set()
        tokens: set[str] = set()
        error = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(error, dict):
            for field in ("status", "code"):
                if isinstance(error.get(field), str):
                    tokens.add(error[field])
            details = error.get("details")
            if isinstance(details, list):
                for detail in details[:16]:
                    if isinstance(detail, dict) and isinstance(detail.get("reason"), str):
                        tokens.add(detail["reason"])
        return tokens

    @staticmethod
    def _retry_after(value: str | None) -> float | None:
        if not value:
            return None
        seconds: float | None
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
        if seconds is None or not math.isfinite(seconds) or seconds <= 0 or seconds > MAX_RETRY_AFTER_SECONDS:
            return None
        return seconds

    # ------------------------------------------------------------------ response parsing

    def _parse_generation(self, payload: Any, model_code: str) -> GenerationResponse:
        if not isinstance(payload, dict):
            raise _error(ProviderErrorCategory.RESPONSE_INVALID)
        request_id = payload.get("responseId")
        request_id = request_id if isinstance(request_id, str) and REQUEST_ID.fullmatch(request_id) else None

        version = payload.get("modelVersion")
        if version is not None and not self._same_model(version, model_code):
            raise _error(ProviderErrorCategory.RESPONSE_INVALID, request_id=request_id)

        feedback = payload.get("promptFeedback")
        if isinstance(feedback, dict) and feedback.get("blockReason"):
            raise _error(ProviderErrorCategory.INVALID_REQUEST, request_id=request_id)

        candidates = payload.get("candidates")
        if not isinstance(candidates, list) or not candidates or not isinstance(candidates[0], dict):
            raise _error(ProviderErrorCategory.RESPONSE_INVALID, request_id=request_id)
        candidate = candidates[0]
        raw_reason = candidate.get("finishReason")
        finish = _FINISH_REASONS.get(raw_reason, FinishReason.OTHER) if isinstance(raw_reason, str) else FinishReason.OTHER

        text = self._candidate_text(candidate)
        if text is None:
            raise _error(ProviderErrorCategory.RESPONSE_INVALID, request_id=request_id)
        if not text:
            category = (ProviderErrorCategory.INVALID_REQUEST if finish is FinishReason.SAFETY
                        else ProviderErrorCategory.RESPONSE_INVALID)
            raise _error(category, request_id=request_id)

        usage = self._usage(payload.get("usageMetadata"), request_id)
        try:
            return GenerationResponse(text=text, provider_request_id=request_id, finish_reason=finish, **usage)
        except (ValidationError, ValueError, TypeError):
            raise _error(ProviderErrorCategory.RESPONSE_INVALID, request_id=request_id) from None

    @staticmethod
    def _same_model(version: Any, model_code: str) -> bool:
        if not isinstance(version, str):
            return False
        version = version.removeprefix("models/")
        return version == model_code or version.startswith(model_code + "-")

    @staticmethod
    def _candidate_text(candidate: Mapping[str, Any]) -> str | None:
        """Concatenate text parts; ``None`` when the structure is not as documented."""
        content = candidate.get("content")
        if content is None:
            return ""  # e.g. a candidate stopped for safety before producing content
        if not isinstance(content, dict):
            return None
        parts = content.get("parts", [])
        if not isinstance(parts, list):
            return None
        pieces: list[str] = []
        for part in parts:
            if not isinstance(part, dict):
                return None
            if part.get("thought") is True:
                continue  # thought summaries are not the answer
            text = part.get("text")
            if text is None:
                continue
            if not isinstance(text, str):
                return None
            pieces.append(text)
        return "".join(pieces)

    @staticmethod
    def _usage(metadata: Any, request_id: str | None) -> dict[str, Any]:
        """Provider-reported counts only. Output includes thinking tokens (billed as output)."""
        unavailable = {"usage_source": UsageSource.UNAVAILABLE}
        if metadata is None:
            return unavailable
        if not isinstance(metadata, dict):
            raise _error(ProviderErrorCategory.RESPONSE_INVALID, request_id=request_id)

        def count(name: str) -> int | None:
            value = metadata.get(name)
            if value is None:
                return None
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise _error(ProviderErrorCategory.RESPONSE_INVALID, request_id=request_id)
            return value

        prompt = count("promptTokenCount")
        candidates = count("candidatesTokenCount")
        thoughts = count("thoughtsTokenCount")
        cached = count("cachedContentTokenCount")
        # Thinking tokens are billed as output ("Output price (including thinking tokens)") and are
        # reported separately from candidatesTokenCount, so output = candidates + thoughts. Without
        # a reported candidates count the output count is unknown (never assumed).
        output = None if candidates is None else candidates + (thoughts or 0)
        if prompt is None and output is None and cached is None:
            return unavailable
        if cached is not None and prompt is not None and cached > prompt:
            raise _error(ProviderErrorCategory.RESPONSE_INVALID, request_id=request_id)
        return {
            "usage_source": UsageSource.PROVIDER_REPORTED,
            "input_tokens": prompt,
            "output_tokens": output,
            "cached_input_tokens": cached,
        }


__all__ = ["API_HOST", "GeminiAdapter", "PROVIDER_ID"]
