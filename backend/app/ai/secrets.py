"""Fail-closed local secret storage for AI provider credentials.

The production implementation is explicitly Windows Credential Manager via
``pywin32.win32cred``. There is no alternate backend or plaintext fallback.
SQLite is deliberately absent from this module.

Credential target names (Batch 8.4 hardening):

* ``GTA6MediaStudio:ai:v2:{namespace}:{provider}:{opaque hex}``: every credential
  written now. ``namespace`` is this installation's credential namespace (32
  lowercase hex characters kept in the installation's database). A store is only
  ever built for a namespace this data root verifiably owns according to the
  per-user ownership registry outside the data root (``app.ai.ownership``), so a
  copied data root never addresses the original's credentials.
* ``GTA6MediaStudio:ai:v1:{provider}:{opaque hex}``: the earlier, shared
  format. Only a store built with ``legacy_access=True`` (the installation the
  ownership registry records as the legacy owner) reads them as a fallback or
  removes them on an explicit key replacement or removal. Every other store never
  reads, overwrites or deletes them; enumeration reports them separately and
  cleanup never deletes them. Nothing migrates them automatically.
"""

from __future__ import annotations

import importlib
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable
from uuid import UUID, uuid4

from pydantic import ConfigDict, SecretStr

from app.ai.contracts import ProviderId, StrictContract

APPLICATION_ID = "GTA6MediaStudio"
TARGET_VERSION = "v2"
TARGET_PREFIX = f"{APPLICATION_ID}:ai:{TARGET_VERSION}"
#: Shared, pre-namespace format: read for compatibility, never written, never cleaned up.
LEGACY_TARGET_PREFIX = f"{APPLICATION_ID}:ai:v1"
_NAMESPACE_LENGTH = 32
CRED_MAX_CREDENTIAL_BLOB_SIZE = 5 * 512
_ERROR_NOT_FOUND = 1168  # ERROR_NOT_FOUND from WinError.h
_FIXED_USERNAME = "GTA6MediaStudio"
_FIXED_COMMENT = "GTA VI Media Studio provider credential"


class SecretStoreError(Exception):
    """Base for safe, value-free secret-storage errors."""

    public_message = "Secure credential storage operation failed."

    def __init__(self) -> None:
        super().__init__(self.public_message)


class SecretStoreUnavailableError(SecretStoreError):
    """The approved OS credential store cannot be used on this host."""

    public_message = "Windows Credential Manager is unavailable on this platform or could not be loaded."


class SecretStoreOperationError(SecretStoreError):
    """An OS credential operation failed; the backend detail is suppressed."""


class SecretNotFoundError(SecretStoreError):
    """A reference has no matching credential in the selected store."""

    public_message = "Credential reference was not found."


class SecretSizeError(SecretStoreError):
    """A credential is empty, invalid UTF-16LE text, or exceeds the OS blob limit."""

    public_message = "Credential value is invalid or exceeds the secure store limit."


class SecretReplacementError(SecretStoreError):
    """Reference activation failed and the original credential was preserved."""

    public_message = "Replacement was not activated; the previous credential is unchanged."


class SecretCleanupState(StrEnum):
    ACTIVATION_UNCERTAIN = "activation_uncertain"
    DECLINED_REPLACEMENT = "declined_replacement"
    OLD_CREDENTIAL = "old_credential"


class SecretCleanupPendingError(SecretStoreError):
    """A credential cleanup failed; references identify safe recovery state."""

    def __init__(
        self,
        state: SecretCleanupState,
        *,
        active_reference: "SecretReference | None" = None,
        stale_reference: "SecretReference | None" = None,
        orphan_reference: "SecretReference | None" = None,
        previous_reference: "SecretReference | None" = None,
    ) -> None:
        self.state = SecretCleanupState(state)
        self.active_reference = active_reference
        self.stale_reference = stale_reference
        self.orphan_reference = orphan_reference
        self.previous_reference = previous_reference
        super().__init__()

    @property
    def public_message(self) -> str:
        return {
            SecretCleanupState.ACTIVATION_UNCERTAIN:
                "Credential activation outcome is uncertain; references were preserved for recovery.",
            SecretCleanupState.DECLINED_REPLACEMENT:
                "Replacement was not activated; an unused credential needs cleanup.",
            SecretCleanupState.OLD_CREDENTIAL:
                "Replacement is active; the previous credential needs cleanup.",
        }[self.state]

    def __repr__(self) -> str:
        return "SecretCleanupPendingError(state=redacted)"


class SecretReference(StrictContract):
    """Non-secret locator; it contains no key material or user identity."""

    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, hide_input_in_errors=True, validate_default=True,
    )

    provider_id: ProviderId
    opaque_id: UUID

    @classmethod
    def new(cls, provider_id: ProviderId) -> "SecretReference":
        return cls(provider_id=provider_id, opaque_id=uuid4())

    def target_in(self, namespace: str) -> str:
        """This installation's target name, from validated non-secret identifiers only."""
        return f"{TARGET_PREFIX}:{validate_namespace(namespace)}:{self.provider_id}:{self.opaque_id.hex}"

    @property
    def legacy_target_name(self) -> str:
        """The shared pre-namespace target name (read and explicit-removal compatibility only)."""
        return f"{LEGACY_TARGET_PREFIX}:{self.provider_id}:{self.opaque_id.hex}"


def validate_namespace(namespace: object) -> str:
    """Return ``namespace`` if it is exactly 32 lowercase hex characters; otherwise fail closed."""
    if (not isinstance(namespace, str) or len(namespace) != _NAMESPACE_LENGTH
            or any(ch not in "0123456789abcdef" for ch in namespace)):
        raise SecretStoreUnavailableError()
    return namespace


@dataclass(frozen=True)
class StoredReference:
    """A credential found in the store: its locator and when it was last written (never its value)."""

    reference: SecretReference
    #: UTC; ``None`` when the store did not report a usable time.
    last_written_at: datetime | None


@dataclass(frozen=True)
class SecretListing:
    """This installation's credentials and the shared legacy ones, without any credential value."""

    #: Credentials in this installation's namespace. Only these can ever be cleaned up.
    references: tuple[StoredReference, ...]
    #: Well-formed credentials in the shared legacy format. Ownership is uncertain: reported, never cleaned up.
    legacy: tuple[StoredReference, ...]
    #: Targets under either prefix that are not exactly in the expected format or are not Generic
    #: credentials. They are reported, never parsed further and never deleted.
    unrecognized: int
    #: Whether this store may read and remove legacy credentials (the verified legacy owner only).
    legacy_access: bool = False


def _parse_reference(rest: str) -> SecretReference | None:
    parts = rest.split(":")
    if len(parts) != 2 or len(parts[1]) != 32:
        return None
    try:
        return SecretReference(provider_id=parts[0], opaque_id=UUID(hex=parts[1]))
    except (ValueError, TypeError):
        return None


def parse_target(target: object, namespace: str) -> SecretReference | None:
    """The reference whose target in ``namespace`` is exactly ``target``, or ``None``. Never raises."""
    prefix = f"{TARGET_PREFIX}:{namespace}:"
    if not isinstance(target, str) or not target.startswith(prefix):
        return None
    reference = _parse_reference(target[len(prefix):])
    return reference if reference is not None and reference.target_in(namespace) == target else None


def parse_legacy_target(target: object) -> SecretReference | None:
    """The reference whose legacy target name is exactly ``target``, or ``None``. Never raises."""
    prefix = LEGACY_TARGET_PREFIX + ":"
    if not isinstance(target, str) or not target.startswith(prefix):
        return None
    reference = _parse_reference(target[len(prefix):])
    return reference if reference is not None and reference.legacy_target_name == target else None


@runtime_checkable
class SecretStore(Protocol):
    """Small OS secret-store contract. The value is masked at Python boundaries."""

    def put(self, reference: SecretReference, value: SecretStr) -> None: ...

    def get(self, reference: SecretReference) -> SecretStr: ...

    def delete(self, reference: SecretReference) -> None:
        """Remove the credential of a reference this installation configured (key replacement or
        removal): this installation's credential and, only with legacy access, a legacy one with the
        same reference."""
        ...

    def delete_owned(self, reference: SecretReference) -> None:
        """Remove only this installation's namespaced credential; never a legacy one. Idempotent."""
        ...

    def contains(self, reference: SecretReference) -> bool: ...

    def list_references(self) -> SecretListing: ...


def _encode_secret(value: SecretStr) -> str:
    if not isinstance(value, SecretStr):
        raise SecretSizeError()
    try:
        text = value.get_secret_value()
        encoded = text.encode("utf-16-le", errors="strict")
    except (UnicodeEncodeError, AttributeError):
        raise SecretSizeError() from None
    if not encoded or "\x00" in text:
        raise SecretSizeError()
    if len(encoded) > CRED_MAX_CREDENTIAL_BLOB_SIZE:
        raise SecretSizeError()
    return text


def _decode_secret(blob: object) -> SecretStr:
    if not isinstance(blob, (bytes, bytearray, memoryview)):
        raise SecretStoreOperationError()
    raw = bytes(blob)
    if not raw or len(raw) > CRED_MAX_CREDENTIAL_BLOB_SIZE:
        raise SecretStoreOperationError()
    try:
        value = raw.decode("utf-16-le", errors="strict")
    except UnicodeDecodeError:
        raise SecretStoreOperationError() from None
    if "\x00" in value:
        raise SecretStoreOperationError()
    return SecretStr(value)


def _error_code(exc: BaseException) -> int | None:
    code = getattr(exc, "winerror", None)
    if isinstance(code, int):
        return code
    args = getattr(exc, "args", ())
    return args[0] if args and isinstance(args[0], int) else None


class WindowsCredentialManagerSecretStore:
    """Windows Generic Credential implementation using only ``win32cred``.

    PyWin32's Unicode ``CredentialBlob`` binding writes UTF-16LE bytes, which
    are decoded the same way on read. Credentials use ``CRED_TYPE_GENERIC`` and
    ``CRED_PERSIST_LOCAL_MACHINE`` (available across logon sessions of this
    same Windows user on this computer). No user name or key is used in a
    target name. Raw pywin32 exceptions are never propagated.
    """

    def __init__(self, namespace: str, *, legacy_access: bool = False) -> None:
        self._namespace = validate_namespace(namespace)
        #: Only the installation recorded as the legacy owner may read or remove legacy v1 credentials.
        self._legacy_access = legacy_access is True
        if sys.platform != "win32":
            raise SecretStoreUnavailableError()
        try:
            self._win32cred = importlib.import_module("win32cred")
        except (ImportError, OSError):
            raise SecretStoreUnavailableError() from None

    def __repr__(self) -> str:
        return "WindowsCredentialManagerSecretStore(namespace=redacted)"

    @staticmethod
    def _checked(reference: SecretReference, target: Callable[[SecretReference], str]) -> str:
        if not isinstance(reference, SecretReference):
            raise SecretStoreOperationError()
        name = target(reference)
        # CRED_MAX_GENERIC_TARGET_NAME_LENGTH is 32767; these formats are far below it.
        if len(name) > 256:
            raise SecretStoreOperationError()
        return name

    def _target(self, reference: SecretReference) -> str:
        return self._checked(reference, lambda ref: ref.target_in(self._namespace))

    def _legacy_target(self, reference: SecretReference) -> str:
        return self._checked(reference, lambda ref: ref.legacy_target_name)

    def put(self, reference: SecretReference, value: SecretStr) -> None:
        blob_text = _encode_secret(value)
        target = self._target(reference)
        try:
            self._win32cred.CredWrite(
                {
                    "Flags": 0,
                    "Type": self._win32cred.CRED_TYPE_GENERIC,
                    "TargetName": target,
                    "Comment": _FIXED_COMMENT,
                    # pywin32 expects Unicode here and stores its UTF-16LE bytes.
                    "CredentialBlob": blob_text,
                    "Persist": self._win32cred.CRED_PERSIST_LOCAL_MACHINE,
                    "UserName": _FIXED_USERNAME,
                    "Attributes": [],
                },
                0,
            )
        except Exception:
            raise SecretStoreOperationError() from None

    def get(self, reference: SecretReference) -> SecretStr:
        """This installation's credential, or else (legacy owner only) a legacy one with the same reference."""
        try:
            return self._read(self._target(reference))
        except SecretNotFoundError:
            if not self._legacy_access:
                raise
            return self._read(self._legacy_target(reference))

    def _read(self, target: str) -> SecretStr:
        try:
            credential = self._win32cred.CredRead(target, self._win32cred.CRED_TYPE_GENERIC, 0)
        except Exception as exc:
            if _error_code(exc) == _ERROR_NOT_FOUND:
                raise SecretNotFoundError() from None
            raise SecretStoreOperationError() from None
        if credential is None:
            raise SecretNotFoundError()
        try:
            return _decode_secret(credential["CredentialBlob"])
        except (KeyError, TypeError):
            raise SecretStoreOperationError() from None

    def _delete_target(self, target: str) -> None:
        try:
            self._win32cred.CredDelete(target, self._win32cred.CRED_TYPE_GENERIC, 0)
        except Exception as exc:
            if _error_code(exc) == _ERROR_NOT_FOUND:
                return
            raise SecretStoreOperationError() from None

    def delete(self, reference: SecretReference) -> None:
        self._delete_target(self._target(reference))
        if self._legacy_access:
            self._delete_target(self._legacy_target(reference))

    def delete_owned(self, reference: SecretReference) -> None:
        self._delete_target(self._target(reference))

    def contains(self, reference: SecretReference) -> bool:
        try:
            self.get(reference)
        except SecretNotFoundError:
            return False
        return True

    def list_references(self) -> SecretListing:
        """This installation's namespace (only) and the shared legacy format. No other namespace is listed."""
        owned, bad_owned = self._enumerate(f"{TARGET_PREFIX}:{self._namespace}:",
                                           lambda target: parse_target(target, self._namespace))
        legacy, bad_legacy = self._enumerate(f"{LEGACY_TARGET_PREFIX}:", parse_legacy_target)
        return SecretListing(references=owned, legacy=legacy, unrecognized=bad_owned + bad_legacy,
                             legacy_access=self._legacy_access)

    def _enumerate(
        self, prefix: str, parse: Callable[[object], SecretReference | None],
    ) -> tuple[tuple[StoredReference, ...], int]:
        """Credentials whose target starts with ``prefix``. Credential blobs are discarded immediately."""
        try:
            credentials = self._win32cred.CredEnumerate(f"{prefix}*", 0)
        except Exception as exc:
            if _error_code(exc) == _ERROR_NOT_FOUND:  # no credential matches the filter
                return (), 0
            raise SecretStoreOperationError() from None
        found: dict[SecretReference, StoredReference] = {}
        unrecognized = 0
        try:
            for credential in credentials or ():
                reference = parse(credential.get("TargetName"))
                if reference is None or credential.get("Type") != self._win32cred.CRED_TYPE_GENERIC:
                    unrecognized += 1
                    continue
                found[reference] = StoredReference(reference, _utc_or_none(credential.get("LastWritten")))
        except Exception:
            raise SecretStoreOperationError() from None
        finally:
            del credentials  # drop the enumerated blobs as soon as possible
        return tuple(found.values()), unrecognized


def _utc_or_none(value: object) -> datetime | None:
    """A credential's FILETIME as UTC. pywin32 may return it naive (FILETIME is UTC) or aware."""
    if not isinstance(value, datetime):
        return None
    try:
        if value.tzinfo is None or value.utcoffset() is None:
            return datetime(value.year, value.month, value.day, value.hour, value.minute, value.second,
                            value.microsecond, tzinfo=UTC)
        return value.astimezone(UTC)
    except (ValueError, OverflowError):
        return None


def create_secret_store(namespace: str, *, legacy_access: bool = False) -> SecretStore:
    """Create the one explicitly supported production backend for this installation, or fail closed.

    Production callers obtain ``namespace`` and ``legacy_access`` only from a verified ownership
    resolution (``app.ai.ownership``); see ``create_ai_runtime``.
    """
    return WindowsCredentialManagerSecretStore(namespace, legacy_access=legacy_access)


class SecretLifecycle:
    """Create, access and replace credentials without coupling to SQLite.

    Replacement writes a fresh reference before asking the caller to activate
    that reference in its metadata transaction. If activation returns ``False``,
    the new credential is cleaned up and the old remains active. If activation
    raises or returns an invalid result, both credentials are preserved because
    commit state may be ambiguous. After successful activation, failure to delete
    the old credential is reported as cleanup-pending with both references.
    """

    def __init__(self, store: SecretStore) -> None:
        self._store = store

    def create(self, provider_id: ProviderId, value: SecretStr) -> SecretReference:
        # Avoid CredWrite's replace-on-same-target behavior on the vanishingly
        # unlikely event of a UUID collision; never overwrite an existing target.
        for _attempt in range(3):
            reference = SecretReference.new(provider_id)
            if not self._store.contains(reference):
                self._store.put(reference, value)
                return reference
        raise SecretStoreOperationError()

    def get(self, reference: SecretReference) -> SecretStr:
        return self._store.get(reference)

    def contains(self, reference: SecretReference) -> bool:
        return self._store.contains(reference)

    def delete(self, reference: SecretReference) -> None:
        self._store.delete(reference)

    def replace(
        self,
        old_reference: SecretReference,
        value: SecretStr,
        *,
        activate_reference: Callable[[SecretReference], bool],
    ) -> SecretReference:
        if not self._store.contains(old_reference):
            raise SecretNotFoundError()

        new_reference = self.create(old_reference.provider_id, value)

        try:
            activated = activate_reference(new_reference)
        except Exception:
            raise SecretCleanupPendingError(
                SecretCleanupState.ACTIVATION_UNCERTAIN,
                orphan_reference=new_reference,
                previous_reference=old_reference,
            ) from None

        if activated is False:
            try:
                self._store.delete(new_reference)
            except SecretStoreError:
                raise SecretCleanupPendingError(
                    SecretCleanupState.DECLINED_REPLACEMENT,
                    active_reference=old_reference,
                    orphan_reference=new_reference,
                ) from None
            raise SecretReplacementError()
        if activated is not True:
            raise SecretCleanupPendingError(
                SecretCleanupState.ACTIVATION_UNCERTAIN,
                orphan_reference=new_reference,
                previous_reference=old_reference,
            )

        try:
            self._store.delete(old_reference)
        except SecretStoreError:
            raise SecretCleanupPendingError(
                SecretCleanupState.OLD_CREDENTIAL,
                active_reference=new_reference,
                stale_reference=old_reference,
            ) from None
        return new_reference
