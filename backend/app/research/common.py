"""Shared errors, validation and canonical hashing for the research services."""

from __future__ import annotations

import hashlib
import json
import unicodedata
import uuid
from datetime import date
from typing import Any
from urllib.parse import urlsplit

from app.runtime.logging_setup import SecretRedactor

MAX_URL = 2048
_REDACTOR = SecretRedactor()


class ResearchNotFoundError(LookupError):
    """No project, source, snapshot, package, version, claim or plan has this public ID."""


class ResearchConflictError(RuntimeError):
    """Not allowed in the current state (archived, stale, unmet gate, hash mismatch, idempotency-key reuse)."""


class SnapshotIntegrityError(RuntimeError):
    """A snapshot's stored bytes no longer match its recorded SHA-256/size, or its file is missing."""


class ResearchValidationError(ValueError):
    """Invalid input. Messages name the field, never the submitted value."""


def new_public_id() -> str:
    return str(uuid.uuid4())


def canonical_sha256(value: Any) -> str:
    """SHA-256 of UTF-8 JSON with sorted keys, compact separators and ``ensure_ascii=False``."""
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def clean_text(field: str, value: str | None, *, required: bool, maximum: int, multiline: bool = False) -> str | None:
    if value is None or not value.strip():
        if required:
            raise ResearchValidationError(f"{field} is required")
        return None
    value = value.strip()
    if len(value) > maximum:
        raise ResearchValidationError(f"{field} must be at most {maximum} characters")
    allowed = {"\n", "\t", "\r"} if multiline else set()
    if any(unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp") and ch not in allowed for ch in value):
        raise ResearchValidationError(f"{field} must not contain control or formatting characters")
    return value


def clean_url(value: str | None) -> str | None:
    """An absolute, lowercase-scheme http(s) URL with a host and no user info. Stored exactly; never fetched."""
    if value is None or not value.strip():
        return None
    value = value.strip()
    if len(value) > MAX_URL:
        raise ResearchValidationError(f"url must be at most {MAX_URL} characters")
    if any(ch.isspace() or unicodedata.category(ch) in ("Cc", "Cf") for ch in value):
        raise ResearchValidationError("url must not contain whitespace or control characters")
    try:
        parts = urlsplit(value)
        _ = parts.port  # raises ValueError for an invalid port
    except ValueError:
        raise ResearchValidationError("url is not a valid absolute http(s) URL") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ResearchValidationError("url must be an absolute http or https URL")
    if parts.username is not None or parts.password is not None:
        raise ResearchValidationError("url must not contain user information (credentials are never stored)")
    if not value.startswith(("http://", "https://")):
        raise ResearchValidationError("url must start with lowercase http:// or https://")
    return value


def clean_date(field: str, value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    value = value.strip()
    try:
        if len(value) != 10:
            raise ValueError
        date.fromisoformat(value)
    except ValueError:
        raise ResearchValidationError(f"{field} must be a calendar date (YYYY-MM-DD)") from None
    return value


def reject_credentials(fields: dict[str, str | None]) -> None:
    for name, value in fields.items():
        if value and _REDACTOR.contains_secret(value):
            raise ResearchValidationError(
                f"{name} appears to contain a credential or secret; credentials are never stored in research data")
