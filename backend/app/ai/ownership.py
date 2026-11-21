"""Canonical installation ownership of AI credentials (M2 Batch 8.4 security remediation).

Problem: the credential namespace lives in the installation's SQLite database, so a copied data
root carries the same namespace and would address the same Windows Credential Manager entries.

Remedy: a per-user **ownership registry outside the data root** (``HKCU``) maps each credential
namespace, and the shared legacy v1 credential format, to exactly one canonical data root. A data
root may use a namespace only when the registry says it owns it. Nothing is ever transferred to
whichever copy starts first.

Registry layout (``HKEY_CURRENT_USER\\Software\\GTA6MediaStudio\\CredentialOwnership``):

* value ``<namespace>`` (``REG_SZ``): ``{"v": 1, "root": "<canonical data root>"}``;
* value ``legacy-v1`` (``REG_SZ``): the same record for the installation allowed to use legacy v1
  credentials.

Every read → validate → write → verify sequence runs while holding one per-user mutex in the
**global** kernel namespace (``Global\\GTA6MediaStudio.CredentialOwnership.<hash of the user SID>``,
see :class:`GlobalUserMutex`), shared by all logon sessions of that user, so no two processes or
sessions can interleave a check and a claim. Atomic value writes are not relied on for that. If the
lock cannot be obtained, nothing changes (fail closed). The registry holds no key, credential value or
secret.

Rules, applied by :meth:`CredentialOwnership.resolve` (automatic, deterministic) and by explicit
user actions:

* **New namespace.** A database without a namespace gets a fresh random one, claimed for this data
  root before it is stored (a crash in between leaves only an unused registry value).
* **Standard location** (``%LOCALAPPDATA%\\GTA6MediaStudio``). An unregistered namespace there is
  claimed automatically, as is legacy v1 access when nobody holds it: the existing standard
  installation keeps its namespace, keys and legacy keys after the upgrade.
* **Custom location, unregistered namespace** → ``unconfirmed``. The user must confirm that this is
  the original installation (refused when the standard installation's database holds the same
  namespace, i.e. this is its copy) or register it as an independent installation.
* **Namespace owned by another data root** → ``foreign`` (a copy, or a moved original). Credentials
  are locked. The user can register an independent installation (new namespace, keys cleared and
  re-entered) or, only if the registered root no longer holds a studio database, transfer ownership.
* **Corrupted or unreadable metadata** → ``invalid`` (fail closed). Nothing is repaired automatically.
* **Legacy v1 credentials** are readable and removable only by the installation recorded as their
  owner; anybody else's store never falls back to or deletes them.

Credential operations require ``owned``. No action ever deletes a credential.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import logging
import os
import sqlite3
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from sqlalchemy import update
from sqlalchemy.dialects.sqlite import insert

from app.ai.secrets import SecretStoreUnavailableError, validate_namespace
from app.config import default_data_root
from app.db.engine import Database
from app.db.models import AIModel, AIProvider, Setting, utc_now
from app.storage.paths import UnsafeDataRootError, check_configured_root

#: ``settings`` key holding this installation's credential namespace (a JSON string; not a secret).
log = logging.getLogger("studio.ai.ownership")

NAMESPACE_SETTING = "ai.credential_namespace"
REGISTRY_KEY = r"Software\GTA6MediaStudio\CredentialOwnership"
#: Prefix of the per-user mutex in the *global* kernel namespace, shared by every logon session of
#: one Windows user (a ``Local\`` name is per session and would let two sessions interleave claims).
MUTEX_PREFIX = r"Global\GTA6MediaStudio.CredentialOwnership."
LEGACY_RECORD = "legacy-v1"
_RECORD_VERSION = 1
_LOCK_TIMEOUT_MS = 15_000
_DATABASE = ("db", "studio.sqlite")

# Expected security descriptor of the ownership mutex, verified by reading back a mutex created by this
# application with mutex_sddl(): control 0x9004 (SE_SELF_RELATIVE | SE_DACL_PROTECTED | SE_DACL_PRESENT),
# two ACCESS_ALLOWED ACEs with flags 0 and mask 0x001F0001 (GA maps to MUTEX_ALL_ACCESS =
# STANDARD_RIGHTS_REQUIRED | SYNCHRONIZE | MUTANT_QUERY_STATE), trustees: the user and LocalSystem.
_SE_DACL_PRESENT = 0x0004
_SE_DACL_PROTECTED = 0x1000
_ACCESS_ALLOWED_ACE_TYPE = 0
_MUTEX_ALL_ACCESS = 0x001F0001
_SYSTEM_SID = "S-1-5-18"


class OwnershipStatus(StrEnum):
    OWNED = "owned"
    UNCONFIRMED = "unconfirmed"
    FOREIGN = "foreign"
    INVALID = "invalid"


class CredentialOwnershipError(SecretStoreUnavailableError):
    """Credentials are locked because this installation does not own its credential namespace."""

    public_message = "AI credentials are locked until this installation's credential ownership is resolved."


class OwnershipRegistryError(Exception):
    """The ownership registry could not be read or written; callers fail closed."""


class OwnershipActionError(Exception):
    """An explicit ownership action is not allowed in the current state; the message is safe text."""


class OwnershipRegistry(Protocol):
    """Per-user records outside the data root. Values are opaque strings; ``None`` means absent."""

    def lock(self) -> AbstractContextManager[None]: ...

    def read(self, name: str) -> str | None: ...

    def write(self, name: str, value: str) -> None: ...


def user_mutex_name(user_sid: str, suffix: str = "") -> str:
    """``Global\\GTA6MediaStudio.CredentialOwnership.<hash>``: one name per Windows user, every session.

    The SID is hashed so the raw SID never appears in object names, logs or the UI. ``suffix`` is
    only for opt-in tests, which must not contend with the production lock.
    """
    if not isinstance(user_sid, str) or not user_sid.startswith("S-1-"):
        raise OwnershipRegistryError()
    digest = hashlib.sha256(user_sid.encode("ascii", "strict")).hexdigest()[:32]
    if suffix and ("\\" in suffix or len(suffix) > 64):
        raise OwnershipRegistryError()
    return f"{MUTEX_PREFIX}{digest}{suffix}"


def mutex_sddl(user_sid: str) -> str:
    """Owner: the user. Protected DACL: full access for that user and LocalSystem only (no inheritance)."""
    return f"O:{user_sid}D:P(A;;GA;;;{user_sid})(A;;GA;;;SY)"


class GlobalUserMutex:
    """A per-user, cross-session named mutex (Windows ``CreateMutex`` + ``WaitForSingleObject``).

    * Created with an explicit security descriptor (:func:`mutex_sddl`). ``CreateMutex`` ignores the
      descriptor when the object already exists, so the owner of the opened object is always read back
      and must be this user: a mutex squatted by another account fails closed instead of being trusted.
    * ``WAIT_ABANDONED`` (a holder died) grants ownership; the protected state is re-validated by the
      caller under the lock, as the documentation advises. ``WAIT_TIMEOUT``, ``WAIT_FAILED``, creation or
      access errors raise :class:`OwnershipRegistryError`, so no ownership change proceeds.
    * The mutex is always released (if acquired) and its handle always closed.
    """

    def __init__(self, name: str, user_sid: str, *, win32event, win32api, win32security,
                 timeout_ms: int = _LOCK_TIMEOUT_MS) -> None:
        self.name = name
        self._sid = user_sid
        self._event, self._api, self._security = win32event, win32api, win32security
        self._timeout_ms = timeout_ms

    def _create(self):
        try:
            descriptor = self._security.ConvertStringSecurityDescriptorToSecurityDescriptor(
                mutex_sddl(self._sid), self._security.SDDL_REVISION_1)
            attributes = self._security.SECURITY_ATTRIBUTES()
            attributes.SECURITY_DESCRIPTOR = descriptor
            attributes.bInheritHandle = False
            return self._event.CreateMutex(attributes, False, self.name)
        except Exception:  # includes ERROR_ACCESS_DENIED for an object we may not open
            raise OwnershipRegistryError() from None

    def descriptor_problem(self, handle) -> str | None:
        """Why the *actual* mutex object's security descriptor is unacceptable, or ``None`` if it matches.

        Read back from the handle (new or pre-existing object alike) with ``GetSecurityInfo``; the policy
        is exactly what :func:`mutex_sddl` produces, as verified on a real mutex created by this
        application: owner = the user; DACL present (not NULL) and protected; exactly two
        ``ACCESS_ALLOWED`` ACEs with no ACE flags (nothing inherited or inheritable) and the mask
        ``MUTEX_ALL_ACCESS``, one for the user and one for LocalSystem. Anything else, including a
        descriptor that cannot be read or parsed, is rejected. pywin32 owns and frees the returned
        descriptor's memory. Reasons contain no SID.
        """
        security = self._security
        try:
            descriptor = security.GetSecurityInfo(
                handle, security.SE_KERNEL_OBJECT,
                security.OWNER_SECURITY_INFORMATION | security.DACL_SECURITY_INFORMATION)
            if security.ConvertSidToStringSid(descriptor.GetSecurityDescriptorOwner()) != self._sid:
                return "owner is not this user"
            control, _revision = descriptor.GetSecurityDescriptorControl()
            dacl = descriptor.GetSecurityDescriptorDacl()
            if not control & _SE_DACL_PRESENT or dacl is None:  # absent, or a NULL DACL (everyone)
                return "no DACL"
            if not control & _SE_DACL_PROTECTED:
                return "DACL is not protected from inheritance"
            if dacl.GetAceCount() != 2:
                return "unexpected number of ACEs"
            trustees = []
            for index in range(2):
                (ace_type, ace_flags), mask, sid = dacl.GetAce(index)
                if ace_type != _ACCESS_ALLOWED_ACE_TYPE:
                    return "unexpected ACE type"
                if ace_flags != 0:
                    return "inherited or inheritable ACE"
                if mask != _MUTEX_ALL_ACCESS:
                    return "unexpected access mask"
                trustees.append(security.ConvertSidToStringSid(sid))
            if sorted(trustees) != sorted([self._sid, _SYSTEM_SID]):
                return "unexpected trustee"
        except Exception:
            return "security descriptor could not be read"
        return None

    @contextmanager
    def held(self) -> Iterator[None]:
        handle = self._create()
        try:
            problem = self.descriptor_problem(handle)
            if problem is not None:  # never waited on, never repaired or replaced
                log.warning("credential ownership lock rejected: %s", problem)
                raise OwnershipRegistryError()
            try:
                result = self._event.WaitForSingleObject(handle, self._timeout_ms)
            except Exception:
                raise OwnershipRegistryError() from None
            if result not in (self._event.WAIT_OBJECT_0, self._event.WAIT_ABANDONED):
                raise OwnershipRegistryError()  # WAIT_TIMEOUT or WAIT_FAILED: never proceed
            try:
                yield
            finally:
                self._event.ReleaseMutex(handle)
        finally:
            self._api.CloseHandle(handle)


class WindowsOwnershipRegistry:
    """``HKCU`` values under one key, serialized by :class:`GlobalUserMutex` across all of the
    user's logon sessions."""

    def __init__(self, key_path: str = REGISTRY_KEY, mutex_suffix: str = "", *,
                 user_sid: str | None = None, timeout_ms: int = _LOCK_TIMEOUT_MS) -> None:
        if sys.platform != "win32":
            raise SecretStoreUnavailableError()
        try:
            self._winreg = importlib.import_module("winreg")
            win32event = importlib.import_module("win32event")
            win32api = importlib.import_module("win32api")
            win32security = importlib.import_module("win32security")
        except (ImportError, OSError):
            raise SecretStoreUnavailableError() from None
        if user_sid is None:
            try:
                from app.storage.acl import current_user_sid

                user_sid = current_user_sid()
            except Exception:
                raise SecretStoreUnavailableError() from None
        self._key_path = key_path
        self._mutex = GlobalUserMutex(user_mutex_name(user_sid, mutex_suffix), user_sid, win32event=win32event,
                                      win32api=win32api, win32security=win32security, timeout_ms=timeout_ms)

    @property
    def mutex_name(self) -> str:
        return self._mutex.name

    def lock(self) -> AbstractContextManager[None]:
        return self._mutex.held()

    def read(self, name: str) -> str | None:
        winreg = self._winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self._key_path, 0, winreg.KEY_READ) as key:
                value, kind = winreg.QueryValueEx(key, name)
        except FileNotFoundError:
            return None
        except OSError:
            raise OwnershipRegistryError() from None
        if kind != winreg.REG_SZ or not isinstance(value, str):
            raise OwnershipRegistryError()
        return value

    def write(self, name: str, value: str) -> None:
        winreg = self._winreg
        try:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, self._key_path, 0,
                                    winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
        except OSError:
            raise OwnershipRegistryError() from None


def create_ownership_registry() -> OwnershipRegistry:
    """The production registry (HKCU), or fail closed."""
    return WindowsOwnershipRegistry()


def canonical_root(path: Path) -> str:
    """A stable identity for a data root: the real path (case-folded), refusing links in it.

    The configured path may not go through a junction or symbolic link (as for the data root
    itself). Other aliases of the same directory (8.3 short names, ``subst`` drives, case) resolve
    to the same real path, so they are the same installation; a copy is a different directory.
    """
    configured = Path(os.path.abspath(Path(path).expanduser()))
    try:
        check_configured_root(configured)
        real = os.path.realpath(configured, strict=True)
    except (UnsafeDataRootError, OSError, ValueError):
        raise OwnershipRegistryError() from None
    return os.path.normcase(os.path.normpath(real))


def _canonical_or_none(path: Path) -> str | None:
    try:
        return canonical_root(path)
    except OwnershipRegistryError:
        return None


def _record(root: str) -> str:
    return json.dumps({"v": _RECORD_VERSION, "root": root}, sort_keys=True)


def _claim(registry: "OwnershipRegistry", name: str, root: str) -> None:
    """Write an ownership record and verify the final state by reading it back (caller holds the lock)."""
    registry.write(name, _record(root))
    if _parse_record(registry.read(name)) != root:
        raise OwnershipRegistryError()


def _parse_record(raw: str | None) -> str | None:
    """The owner root of a record, ``None`` if absent; a malformed record raises (fail closed)."""
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        raise OwnershipRegistryError() from None
    if (not isinstance(data, dict) or set(data) != {"v", "root"} or data["v"] != _RECORD_VERSION
            or not isinstance(data["root"], str) or not data["root"]):
        raise OwnershipRegistryError()
    return data["root"]


def _decode_namespace(value_json: object) -> str:
    try:
        value = json.loads(value_json) if isinstance(value_json, str) else None
    except ValueError:
        value = None
    return validate_namespace(value)


def read_namespace(database: Database) -> str | None:
    """The stored namespace, ``None`` if none yet. A malformed value raises (fail closed)."""
    with database.read() as session:
        stored = session.get(Setting, NAMESPACE_SETTING)
        return None if stored is None else _decode_namespace(stored.value_json)


def _database_at(root: str) -> Path:
    return Path(root).joinpath(*_DATABASE)


def _namespace_in_file(path: Path) -> str | None:
    """Read another installation's namespace without writing to its database. Errors raise."""
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5)
    try:
        row = connection.execute("SELECT value_json FROM settings WHERE key = ?", (NAMESPACE_SETTING,)).fetchone()
    finally:
        connection.close()
    return None if row is None else _decode_namespace(row[0])


@dataclass(frozen=True)
class CredentialAccess:
    status: OwnershipStatus
    #: Internal only; never returned by the API or logged.
    namespace: str | None
    #: This installation may read and remove legacy v1 credentials.
    legacy_access: bool
    standard_location: bool
    #: ``foreign`` only: the registered owner's data root still holds a studio database.
    original_present: bool
    #: Allowed explicit actions in this state.
    can_confirm: bool
    can_register_independent: bool
    can_transfer: bool
    #: ``owned`` custom installation that may explicitly claim legacy v1 credentials.
    legacy_claimable: bool
    #: Fixed, user-facing explanation (no paths or identifiers).
    reason: str


_REASONS = {
    "owned": "This installation owns its AI credentials.",
    "unconfirmed": (
        "This installation uses a custom data folder whose AI credentials were never registered. Confirm that "
        "this is the original installation, or register it as an independent installation."),
    "foreign_present": (
        "This data folder is a copy of another installation, which still owns these AI credentials. Register this "
        "copy as an independent installation and add its API keys again."),
    "foreign_moved": (
        "These AI credentials belong to an installation at another location, which no longer has a database. If "
        "you moved this installation, transfer ownership here; otherwise register it as an independent "
        "installation."),
    "invalid": (
        "AI credential ownership could not be verified (missing, damaged or unreadable ownership information, or "
        "an unsupported data folder path). AI credentials stay locked."),
    "copy_of_standard": (
        "The standard installation's database uses the same credentials, so this folder is its copy. Register it "
        "as an independent installation instead."),
}


class CredentialOwnership:
    """Ownership of this installation's credential namespace, resolved against the registry."""

    def __init__(
        self,
        database: Database,
        data_root: Path,
        registry_factory: Callable[[], OwnershipRegistry] | None = None,
        *,
        standard_root: Path | None = None,
    ) -> None:
        self._database = database
        self._data_root = Path(data_root)
        # Late-bound so the test suite can replace the production registry module-wide.
        self._registry_factory = registry_factory or (lambda: create_ownership_registry())
        self._standard_root = Path(standard_root) if standard_root is not None else default_data_root()
        self._local = threading.Lock()  # one claim at a time inside this process as well

    # -- resolution ------------------------------------------------------------------------

    def resolve(self) -> CredentialAccess:
        """Current ownership, after the automatic claims that are always safe (see the module docstring)."""
        try:
            registry = self._registry_factory()
        except SecretStoreUnavailableError:
            raise
        except Exception:
            return self._invalid()
        try:
            with self._local, registry.lock():
                return self._resolve_locked(registry)
        except OwnershipRegistryError:
            return self._invalid()

    def _invalid(self, *, can_register_independent: bool = False) -> CredentialAccess:
        return CredentialAccess(OwnershipStatus.INVALID, None, False, False, False, False,
                                can_register_independent, False, False, _REASONS["invalid"])

    def _roots(self) -> tuple[str, str | None]:
        return canonical_root(self._data_root), _canonical_or_none(self._standard_root)

    def _resolve_locked(self, registry: OwnershipRegistry) -> CredentialAccess:
        root, standard = self._roots()
        is_standard = root == standard
        try:
            namespace = read_namespace(self._database)
        except SecretStoreUnavailableError:
            # A damaged stored namespace: only an independent registration (which replaces it) helps.
            return self._invalid(can_register_independent=True)
        if namespace is None:
            namespace = uuid4().hex
            _claim(registry, namespace, root)  # claim first; a crash leaves only an unused value
            self._store_namespace(namespace)
            stored = read_namespace(self._database)
            if stored != namespace:
                raise OwnershipRegistryError()
            owner = root
        else:
            try:
                owner = _parse_record(registry.read(namespace))
            except OwnershipRegistryError:
                return self._invalid(can_register_independent=True)
            if owner is None and is_standard:
                _claim(registry, namespace, root)
                owner = root
        if owner is None:
            return CredentialAccess(OwnershipStatus.UNCONFIRMED, namespace, False, False, False, True, True, False,
                                    False, _REASONS["unconfirmed"])
        if owner != root:
            present = _database_at(owner).is_file()
            return CredentialAccess(OwnershipStatus.FOREIGN, namespace, False, is_standard, present, False, True,
                                    not present, False, _REASONS["foreign_present" if present else "foreign_moved"])
        legacy_access, legacy_claimable = self._legacy_locked(registry, root, is_standard)
        return CredentialAccess(OwnershipStatus.OWNED, namespace, legacy_access, is_standard, False, legacy_claimable,
                                False, False, legacy_claimable, _REASONS["owned"])

    def _legacy_locked(self, registry: OwnershipRegistry, root: str, is_standard: bool) -> tuple[bool, bool]:
        """(legacy access, legacy claimable by explicit confirmation) for an owned installation."""
        try:
            owner = _parse_record(registry.read(LEGACY_RECORD))
        except OwnershipRegistryError:
            return False, False  # damaged legacy record: no access, no automatic repair
        if owner is None and is_standard:
            _claim(registry, LEGACY_RECORD, root)
            owner = root
        if owner is not None:
            return owner == root, False
        return False, not self._standard_has_database()

    def _standard_has_database(self) -> bool:
        """Legacy v1 credentials belong to the standard installation whenever it has a database."""
        return self._standard_root.joinpath(*_DATABASE).is_file()

    def _store_namespace(self, namespace: str) -> None:
        with self._database.write() as session:
            session.execute(insert(Setting).values(
                key=NAMESPACE_SETTING, value_json=json.dumps(namespace), updated_at=utc_now(),
            ).on_conflict_do_update(index_elements=["key"],
                                    set_={"value_json": json.dumps(namespace), "updated_at": utc_now()}))

    # -- explicit actions ------------------------------------------------------------------

    def _action(self, run: Callable[[OwnershipRegistry, CredentialAccess], None]) -> CredentialAccess:
        registry = self._registry_factory()
        try:
            with self._local, registry.lock():
                current = self._resolve_locked(registry)
                run(registry, current)
                return self._resolve_locked(registry)
        except OwnershipRegistryError:
            raise OwnershipActionError("credential ownership could not be updated; nothing was changed") from None

    def confirm_original(self) -> CredentialAccess:
        """The user confirms that this custom-location installation is the original one."""

        def run(registry: OwnershipRegistry, current: CredentialAccess) -> None:
            if not current.can_confirm:
                raise OwnershipActionError("confirming ownership is not possible in the current state")
            root, standard = self._roots()
            if current.status is OwnershipStatus.UNCONFIRMED:
                assert current.namespace is not None
                if standard is not None and standard != root and _database_at(standard).is_file():
                    try:
                        standard_namespace = _namespace_in_file(_database_at(standard))
                    except Exception:
                        raise OwnershipActionError(
                            "the standard installation's database could not be checked; nothing was changed") from None
                    if standard_namespace == current.namespace:
                        raise OwnershipActionError(_REASONS["copy_of_standard"])
                if _parse_record(registry.read(current.namespace)) is not None:
                    raise OwnershipActionError("another installation registered these credentials first")
                _claim(registry, current.namespace, root)
            if _parse_record(registry.read(LEGACY_RECORD)) is None and not self._standard_has_database():
                _claim(registry, LEGACY_RECORD, root)

        return self._action(run)

    def register_independent(self) -> CredentialAccess:
        """Give this installation a new namespace. Its keys are cleared and must be added again.

        No credential is deleted: the previous namespace's credentials stay with their owner.
        """

        def run(registry: OwnershipRegistry, current: CredentialAccess) -> None:
            if not current.can_register_independent:
                raise OwnershipActionError("this installation already owns its credentials")
            root, _standard = self._roots()
            namespace = uuid4().hex
            _claim(registry, namespace, root)  # claim first; a crash leaves only an unused value
            now = utc_now()
            with self._database.write() as session:
                session.execute(insert(Setting).values(
                    key=NAMESPACE_SETTING, value_json=json.dumps(namespace), updated_at=now,
                ).on_conflict_do_update(index_elements=["key"],
                                        set_={"value_json": json.dumps(namespace), "updated_at": now}))
                session.execute(update(AIProvider).values(
                    secret_ref=None, key_updated_at=None, updated_at=now,
                    last_test_status=None, last_tested_at=None, last_test_error_code=None,
                ))
                session.execute(update(AIModel).values(availability="unknown", last_validated_at=None))

        return self._action(run)

    def transfer(self) -> CredentialAccess:
        """Move ownership here from a registered location that no longer holds a studio database."""

        def run(registry: OwnershipRegistry, current: CredentialAccess) -> None:
            if not current.can_transfer or current.namespace is None:
                raise OwnershipActionError("transferring ownership is not possible in the current state")
            root, _standard = self._roots()
            previous = _parse_record(registry.read(current.namespace))
            if previous is None or previous == root or _database_at(previous).is_file():
                raise OwnershipActionError("the original installation still exists; register an independent one")
            _claim(registry, current.namespace, root)
            try:
                legacy_owner = _parse_record(registry.read(LEGACY_RECORD))
            except OwnershipRegistryError:
                legacy_owner = None  # a damaged legacy record is left exactly as it is
            if legacy_owner == previous:
                _claim(registry, LEGACY_RECORD, root)

        return self._action(run)

    def current_namespace(self) -> str | None:
        """For read-only diagnostics in tests; never exposed by the API."""
        return read_namespace(self._database)


__all__ = [
    "GlobalUserMutex", "LEGACY_RECORD", "MUTEX_PREFIX", "NAMESPACE_SETTING", "REGISTRY_KEY", "CredentialAccess", "CredentialOwnership",
    "CredentialOwnershipError", "OwnershipActionError", "OwnershipRegistry", "OwnershipRegistryError",
    "OwnershipStatus", "WindowsOwnershipRegistry", "canonical_root", "create_ownership_registry", "mutex_sddl",
    "read_namespace", "user_mutex_name",
]
