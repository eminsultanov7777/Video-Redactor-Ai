"""AI provider management endpoints (M2 Batch 6).

Configuration and read-only status only. Nothing here calls a provider: the
connection test is queued as an ``ai.provider_test`` job and runs in the worker.

API keys are write-only. ``PUT /providers/{id}/key`` accepts a key and answers
with whether a key is configured; no endpoint returns a key or any part of it,
and validation errors on these routes never echo submitted values (see
:func:`install_validation_handler`). Responses that describe key state are sent
with ``Cache-Control: no-store``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, FastAPI, HTTPException, Path, Query, Request, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from app.ai.admin import AdminError, AdminErrorKind, AIAdmin
from app.ai.contracts import ModelId, ProviderId
from app.db.models import AI_USAGE_OUTCOMES, from_utc_text, to_utc_text
from app.jobs.queue import JobQueue, UnsafePayloadError
from app.jobs.runtime import HandlerRegistry, InvalidJobInputError
from app.projects.service import public_ids_for_internal_ids

PREFIX = "/api/v1/ai"
router = APIRouter(prefix=PREFIX, tags=["ai"])

MAX_API_KEY_LENGTH = 512

ProviderPath = Annotated[str, Path(pattern=r"^[a-z][a-z0-9_-]{0,63}$", max_length=64)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class ProviderOut(_Strict):
    id: str
    display_name: str
    enabled: bool
    key_configured: bool
    key_updated_at: datetime | None
    last_test_status: Literal["succeeded", "failed"] | None
    last_tested_at: datetime | None
    #: A provider error category such as ``authentication``; never provider-supplied text.
    last_test_error_code: str | None


class ProviderUpdateIn(_Strict):
    enabled: bool


class ApiKeyIn(_Strict):
    #: Write-only. Stored in the OS credential store; never returned, logged or stored in SQLite.
    api_key: SecretStr = Field(min_length=1, max_length=MAX_API_KEY_LENGTH)

    @field_validator("api_key")
    @classmethod
    def printable_ascii(cls, value: SecretStr) -> SecretStr:
        text = value.get_secret_value()
        if text != text.strip() or any(not 0x21 <= ord(ch) <= 0x7E for ch in text):
            raise ValueError("the API key must be printable ASCII without spaces")
        return value


class KeyStatusOut(_Strict):
    provider_id: str
    key_configured: bool
    key_updated_at: datetime | None


class ModelOut(_Strict):
    id: str
    provider_id: str
    provider_model_id: str
    display_name: str
    registered: bool
    curated: bool
    enabled: bool
    availability: Literal["available", "unavailable", "unknown"] = Field(description=(
        "available: provider metadata lists the model for text generation (metadata-confirmed; "
        "generation access, quota and tier are not verified). unavailable: not available for text generation "
        "according to the last check, either because the provider reported the model as not found or because "
        "its metadata does not offer text generation (the ai.model_check job result's reason says which). "
        "unknown: not checked, inconclusive, or reset by a key change."))
    context_window_tokens: int | None
    max_output_tokens: int | None
    #: ``free`` or ``paid`` as listed by the provider when the catalog was verified; informational.
    pricing_tier: Literal["free", "paid"] | None
    price_configured: bool
    is_default: bool
    #: When a model check last decided availability; ``null`` if never or since the key changed.
    last_validated_at: datetime | None
    check_supported: bool = Field(description=(
        "Whether POST /api/v1/ai/models/check can check this provider's models from metadata without generation. "
        "False for OpenRouter: its availability under the enforced privacy settings cannot be verified yet."))


class ModelCheckIn(_Strict):
    model_id: ModelId


class DefaultModelIn(_Strict):
    model_id: ModelId


class DefaultModelOut(_Strict):
    model_id: str | None
    provider_id: str | None
    updated_at: datetime | None
    usable: bool = Field(description=(
        "The gateway will attempt generation with this model: provider and model enabled and availability "
        "metadata-confirmed. It does not guarantee the provider accepts the request."))


class ProviderTestIn(_Strict):
    """Empty: the job uses the configured key and default timeout."""


class ProviderTestOut(_Strict):
    job_id: str
    status: str
    status_url: str


class ProviderCredentialsOut(_Strict):
    provider_id: str
    active: Literal["none", "present", "missing"] = Field(description=(
        "none: no API key configured. present: the configured key's credential exists in Windows Credential "
        "Manager. missing: a key is configured but its credential is gone; add the key again."))
    active_legacy: bool = Field(description=(
        "The configured key is stored in the shared pre-namespace format. It still works; replacing the key "
        "stores it in this installation's namespace."))
    unused: int = Field(description=(
        "This installation's stored credentials of this provider that are not the configured key."))
    unused_recent: int = Field(description="Of unused: written in the last 10 minutes. Cleanup keeps them.")
    unused_unknown_time: int = Field(description=(
        "Of unused: the credential store reported no usable write time. Cleanup keeps them."))
    unused_cleanable: int = Field(description="Of unused: what an explicit cleanup would delete now.")
    oldest_unused_written_at: datetime | None


class CredentialReportOut(_Strict):
    """Counts and timestamps only: never a credential value, target name, namespace or reference."""

    providers: list[ProviderCredentialsOut]
    unregistered_provider: int = Field(description=(
        "This installation's credentials of provider IDs it does not register. Reported, never deleted."))
    legacy_uncertain: int = Field(description=(
        "Credentials in the shared pre-namespace format that are not this installation's configured key. "
        "Another installation may own them: reported, never deleted."))
    unrecognized: int = Field(description=(
        "Credentials under this application's prefixes in an unexpected format. Reported, never deleted."))
    checked_at: datetime
    cleanup_enabled: bool = Field(description=(
        "Whether explicit credential cleanup is enabled in this installation (STUDIO_ENABLE_CREDENTIAL_CLEANUP). "
        "Disabled by default until the cross-session ownership-lock verification has passed."))


class CredentialCleanupIn(_Strict):
    provider_id: ProviderId
    #: Must be ``true``: deleting credentials is never done without an explicit confirmation.
    confirm: Literal[True]


class ConfirmIn(_Strict):
    #: Must be ``true``: ownership changes are never made without an explicit confirmation.
    confirm: Literal[True]


class CredentialOwnershipOut(_Strict):
    """Never contains a namespace, a registry path or a data folder path."""

    status: Literal["owned", "unconfirmed", "foreign", "invalid"] = Field(description=(
        "owned: this installation owns its AI credentials. unconfirmed: a custom data folder whose credentials were "
        "never registered (confirm it is the original, or register it as independent). foreign: another "
        "installation owns these credentials (this folder is a copy, or the original moved). invalid: ownership "
        "could not be verified. Credential operations, including cleanup, require owned."))
    legacy_access: bool = Field(description="This installation may use credentials saved by older versions.")
    standard_location: bool
    original_present: bool = Field(description="foreign only: the owning installation still has a database.")
    can_confirm: bool
    can_register_independent: bool
    can_transfer: bool
    legacy_claimable: bool = Field(description=(
        "owned custom installation that may confirm it is the original to use credentials saved by older versions."))
    message: str


class UsageOut(_Strict):
    id: str
    provider_id: str
    model_id: str | None
    purpose: str
    outcome: str
    error_category: str | None
    requested_at: datetime
    completed_at: datetime | None
    input_tokens: int | None
    output_tokens: int | None
    cached_input_tokens: int | None
    usage_source: str
    #: Billionths of ``currency``; ``null`` means unknown, never zero.
    cost_nano_units: int | None
    currency: str | None
    cost_source: str
    job_id: str | None
    project_id: str | None = Field(description="Public project UUID; null for unassigned/system work")


class UsageListOut(_Strict):
    usage: list[UsageOut]
    next_cursor: str | None


class CostTotalOut(_Strict):
    currency: str
    cost_nano_units: int
    attempts: int


class UsageGroupOut(_Strict):
    provider_id: str
    model_id: str | None
    attempts: int
    succeeded: int
    input_tokens: int | None
    output_tokens: int | None
    attempts_with_unknown_usage: int
    costs: list[CostTotalOut]
    attempts_with_unknown_cost: int


class UsageSummaryOut(_Strict):
    since: datetime | None
    until: datetime | None
    groups: list[UsageGroupOut]


_STATUS = {
    AdminErrorKind.NOT_FOUND: status.HTTP_404_NOT_FOUND,
    AdminErrorKind.CONFLICT: status.HTTP_409_CONFLICT,
    AdminErrorKind.INVALID: status.HTTP_422_UNPROCESSABLE_CONTENT,
    AdminErrorKind.UNAVAILABLE: status.HTTP_503_SERVICE_UNAVAILABLE,
    AdminErrorKind.INTERNAL: status.HTTP_500_INTERNAL_SERVER_ERROR,
}


def _admin(request: Request) -> AIAdmin:
    return request.app.state.ai_runtime.admin


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except AdminError as exc:
        raise HTTPException(_STATUS[exc.kind], exc.message) from None


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


@router.get("/providers", response_model=list[ProviderOut])
def list_providers(request: Request, response: Response) -> list[ProviderOut]:
    _no_store(response)
    return [ProviderOut(**vars(item)) for item in _call(_admin(request).list_providers)]


@router.get("/providers/{provider_id}", response_model=ProviderOut)
def get_provider(request: Request, response: Response, provider_id: ProviderPath) -> ProviderOut:
    _no_store(response)
    return ProviderOut(**vars(_call(_admin(request).get_provider, provider_id)))


@router.put("/providers/{provider_id}", response_model=ProviderOut)
def update_provider(request: Request, response: Response, provider_id: ProviderPath,
                    body: ProviderUpdateIn) -> ProviderOut:
    """Enable or disable a provider. Enabling registers its curated models (availability unknown)."""
    _no_store(response)
    return ProviderOut(**vars(_call(_admin(request).set_provider_enabled, provider_id, body.enabled)))


@router.put("/providers/{provider_id}/key", response_model=KeyStatusOut)
def put_key(request: Request, response: Response, provider_id: ProviderPath, body: ApiKeyIn) -> KeyStatusOut:
    """Add or replace the provider's API key. The key is never returned."""
    _no_store(response)
    result = _call(_admin(request).set_key, provider_id, body.api_key)
    return KeyStatusOut(**vars(result))


@router.delete("/providers/{provider_id}/key", response_model=KeyStatusOut)
def delete_key(request: Request, response: Response, provider_id: ProviderPath) -> KeyStatusOut:
    _no_store(response)
    return KeyStatusOut(**vars(_call(_admin(request).delete_key, provider_id)))


@router.post("/providers/{provider_id}/test", response_model=ProviderTestOut,
             status_code=status.HTTP_202_ACCEPTED)
def test_provider(request: Request, provider_id: ProviderPath, body: ProviderTestIn) -> ProviderTestOut:
    """Queue an ``ai.provider_test`` job; poll ``status_url`` for the outcome."""
    _call(_admin(request).ensure_testable, provider_id)
    registry: HandlerRegistry = request.app.state.registry
    queue: JobQueue = request.app.state.queue
    try:
        job = registry.enqueue(queue, "ai.provider_test", {"provider_id": provider_id})
    except (UnsafePayloadError, InvalidJobInputError):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid provider test request") from None
    return ProviderTestOut(job_id=job.id, status=job.status, status_url=f"/api/v1/jobs/{job.id}")


@router.get("/models", response_model=list[ModelOut])
def list_models(request: Request, provider: ProviderId | None = Query(default=None)) -> list[ModelOut]:
    return [ModelOut(**vars(item)) for item in _call(_admin(request).list_models, provider)]


@router.post("/models/check", response_model=ProviderTestOut, status_code=status.HTTP_202_ACCEPTED)
def check_model(request: Request, body: ModelCheckIn) -> ProviderTestOut:
    """Queue an ``ai.model_check`` job (one metadata request, no generation); poll ``status_url``."""
    _call(_admin(request).ensure_model_checkable, body.model_id)
    registry: HandlerRegistry = request.app.state.registry
    queue: JobQueue = request.app.state.queue
    try:
        job = registry.enqueue(queue, "ai.model_check", {"model_id": body.model_id})
    except (UnsafePayloadError, InvalidJobInputError):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid model check request") from None
    return ProviderTestOut(job_id=job.id, status=job.status, status_url=f"/api/v1/jobs/{job.id}")


@router.get("/default-model", response_model=DefaultModelOut)
def get_default_model(request: Request) -> DefaultModelOut:
    return DefaultModelOut(**vars(_call(_admin(request).get_default)))


@router.put("/default-model", response_model=DefaultModelOut)
def put_default_model(request: Request, body: DefaultModelIn) -> DefaultModelOut:
    return DefaultModelOut(**vars(_call(_admin(request).set_default, body.model_id)))


@router.get("/credentials", response_model=CredentialReportOut)
def credential_report(request: Request, response: Response) -> CredentialReportOut:
    """Compare stored credentials with the configured keys. Read-only; nothing is deleted."""
    _no_store(response)
    report = _call(_admin(request).credential_report)
    return CredentialReportOut(
        providers=[ProviderCredentialsOut(**vars(item)) for item in report.providers],
        unregistered_provider=report.unregistered_provider, legacy_uncertain=report.legacy_uncertain,
        unrecognized=report.unrecognized, checked_at=report.checked_at,
        cleanup_enabled=_cleanup_enabled(request),
    )


def _cleanup_enabled(request: Request) -> bool:
    return bool(getattr(request.app.state.settings, "enable_credential_cleanup", False))


@router.post("/credentials/cleanup", response_model=ProviderTestOut, status_code=status.HTTP_202_ACCEPTED)
def cleanup_credentials(request: Request, response: Response, body: CredentialCleanupIn) -> ProviderTestOut:
    """Queue an ``ai.credential_cleanup`` job for one provider; poll ``status_url``.

    Deletes only that provider's unused credentials in this installation's namespace written more than
    10 minutes ago. The configured key, legacy shared-format credentials and other installations'
    credentials are never deleted. Requires ``confirm: true``.
    """
    _no_store(response)
    if not _cleanup_enabled(request):
        raise HTTPException(status.HTTP_409_CONFLICT, "credential cleanup is disabled in this release")
    _call(_admin(request).ensure_cleanable, body.provider_id)
    registry: HandlerRegistry = request.app.state.registry
    queue: JobQueue = request.app.state.queue
    try:
        job = registry.enqueue(queue, "ai.credential_cleanup", {"provider_id": body.provider_id})
    except (UnsafePayloadError, InvalidJobInputError):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid credential cleanup request") from None
    return ProviderTestOut(job_id=job.id, status=job.status, status_url=f"/api/v1/jobs/{job.id}")


def _ownership_out(access) -> CredentialOwnershipOut:
    return CredentialOwnershipOut(
        status=access.status.value, legacy_access=access.legacy_access, standard_location=access.standard_location,
        original_present=access.original_present, can_confirm=access.can_confirm,
        can_register_independent=access.can_register_independent, can_transfer=access.can_transfer,
        legacy_claimable=access.legacy_claimable, message=access.reason,
    )


@router.get("/credentials/ownership", response_model=CredentialOwnershipOut)
def credential_ownership(request: Request, response: Response) -> CredentialOwnershipOut:
    """Whether this installation owns its AI credentials. Never deletes or transfers anything implicitly."""
    _no_store(response)
    return _ownership_out(_call(_admin(request).credential_ownership))


@router.post("/credentials/ownership/confirm", response_model=CredentialOwnershipOut)
def confirm_credential_ownership(request: Request, response: Response, body: ConfirmIn) -> CredentialOwnershipOut:
    """Confirm that this custom-location installation is the original one (refused for a known copy)."""
    _no_store(response)
    return _ownership_out(_call(_admin(request).confirm_credential_ownership))


@router.post("/credentials/ownership/register-independent", response_model=CredentialOwnershipOut)
def register_independent_installation(request: Request, response: Response,
                                      body: ConfirmIn) -> CredentialOwnershipOut:
    """Give this installation its own credentials. Its API keys are cleared and must be added again; no
    credential is deleted."""
    _no_store(response)
    return _ownership_out(_call(_admin(request).register_independent_installation))


@router.post("/credentials/ownership/transfer", response_model=CredentialOwnershipOut)
def transfer_credential_ownership(request: Request, response: Response, body: ConfirmIn) -> CredentialOwnershipOut:
    """Move ownership here from a registered location that no longer holds a studio database."""
    _no_store(response)
    return _ownership_out(_call(_admin(request).transfer_credential_ownership))


CURSOR_SEPARATOR = "~"


def _decode_usage_cursor(value: str) -> tuple[datetime, str]:
    at, separator, row_id = value.partition(CURSOR_SEPARATOR)
    try:
        if not separator or len(row_id) != 36:
            raise ValueError
        return from_utc_text(at), row_id
    except ValueError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid cursor") from None


@router.get("/usage", response_model=UsageListOut)
def list_usage(
    request: Request,
    provider: ProviderId | None = Query(default=None),
    model: ModelId | None = Query(default=None),
    purpose: str | None = Query(default=None, pattern=r"^[a-z][a-z0-9_.-]{0,63}$"),
    outcome: Literal[AI_USAGE_OUTCOMES] | None = Query(default=None),  # type: ignore[valid-type]
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None, max_length=80, description="next_cursor of the previous page"),
) -> UsageListOut:
    before = _decode_usage_cursor(cursor) if cursor is not None else None
    rows = _call(_admin(request).list_usage, provider_id=provider, model_id=model, purpose=purpose,
                 outcome=outcome, limit=limit + 1, before=before)
    page, more = rows[:limit], len(rows) > limit
    next_cursor = f"{to_utc_text(page[-1].requested_at)}{CURSOR_SEPARATOR}{page[-1].id}" if more else None
    project_ids = public_ids_for_internal_ids(request.app.state.database, [row.project_id for row in page])
    return UsageListOut(usage=[UsageOut(**{**vars(row), "project_id": project_ids.get(row.project_id)})
                               for row in page], next_cursor=next_cursor)


@router.get("/usage/summary", response_model=UsageSummaryOut)
def usage_summary(
    request: Request,
    since: datetime | None = Query(default=None, description="inclusive, timezone-aware"),
    until: datetime | None = Query(default=None, description="exclusive, timezone-aware"),
) -> UsageSummaryOut:
    for value in (since, until):
        if value is not None and value.utcoffset() is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "since/until need a timezone")
    groups = _call(_admin(request).usage_summary, since=since, until=until)
    return UsageSummaryOut(since=since, until=until, groups=[
        UsageGroupOut(**{**vars(group), "costs": [CostTotalOut(**vars(cost)) for cost in group.costs]})
        for group in groups
    ])


def install_validation_handler(app: FastAPI) -> None:
    """Validation errors on AI routes omit submitted values (``input``/``ctx``) so a key is never echoed."""
    default = app.exception_handlers.get(RequestValidationError)

    async def handler(request: Request, exc: RequestValidationError):
        if request.url.path == PREFIX or request.url.path.startswith(PREFIX + "/"):
            errors = [{key: error[key] for key in ("type", "loc", "msg") if key in error} for error in exc.errors()]
            return JSONResponse(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                                content=jsonable_encoder({"detail": errors}),
                                headers={"Cache-Control": "no-store"})
        if default is not None:
            return await default(request, exc)
        from fastapi.exception_handlers import request_validation_exception_handler
        return await request_validation_exception_handler(request, exc)

    app.add_exception_handler(RequestValidationError, handler)


__all__ = ["install_validation_handler", "router"]
