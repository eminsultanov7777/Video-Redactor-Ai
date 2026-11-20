"""Test-only SecretStore fakes. Never imported by production application modules."""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import SecretStr

from app.ai.secrets import (
    SecretListing,
    SecretNotFoundError,
    SecretReference,
    SecretStoreOperationError,
    StoredReference,
)

#: A fixed throwaway namespace for tests (32 lowercase hex characters).
TEST_NAMESPACE = "0123456789abcdef0123456789abcdef"
OTHER_NAMESPACE = "fedcba9876543210fedcba9876543210"
FAKE_BACKEND_CANARY = "AIza-new-secret-canary-9d2a"


class InMemorySecretStore:
    """Portable fake with deterministic failure injection and masked repr.

    One installation's namespace (``_items``) plus shared legacy-format credentials (``legacy``),
    mirroring the Windows store: ``get`` falls back to a legacy credential, ``delete`` removes
    both, ``delete_owned`` and ``put`` touch only the namespace. ``written_at`` records when each
    credential was written (``clock()``, UTC); tests may change it to simulate old credentials.
    ``unrecognized`` simulates malformed targets under the prefixes.
    """

    def __init__(self) -> None:
        self._items: dict[SecretReference, SecretStr] = {}
        self.legacy: dict[SecretReference, SecretStr] = {}
        self.legacy_written_at: dict[SecretReference, datetime | None] = {}
        self._fail_next: set[str] = set()
        self.written_at: dict[SecretReference, datetime | None] = {}
        self.unrecognized = 0
        #: Mirrors ``WindowsCredentialManagerSecretStore(legacy_access=...)``: the verified legacy owner only.
        self.legacy_access = True
        self.clock = lambda: datetime.now(UTC)
        #: Called with the reference just before ``delete``/``delete_owned`` removes it (to simulate races).
        self.before_delete = None

    def __repr__(self) -> str:
        return f"InMemorySecretStore(entries={len(self._items)})"

    def fail_next(self, operation: str) -> None:
        self._fail_next.add(operation)

    def _maybe_fail(self, operation: str) -> None:
        if operation in self._fail_next:
            self._fail_next.remove(operation)
            raise SecretStoreOperationError()

    def put(self, reference: SecretReference, value: SecretStr) -> None:
        self._maybe_fail("put")
        if not isinstance(value, SecretStr):
            raise SecretStoreOperationError()
        self._items[reference] = value
        self.written_at[reference] = self.clock()

    def put_legacy(self, reference: SecretReference, value: SecretStr, written_at: datetime | None) -> None:
        """Simulate a credential written in the shared pre-namespace format."""
        self.legacy[reference] = value
        self.legacy_written_at[reference] = written_at

    def get(self, reference: SecretReference) -> SecretStr:
        self._maybe_fail("get")
        try:
            return self._items[reference]
        except KeyError:
            pass
        if not self.legacy_access:
            raise SecretNotFoundError()
        try:
            return self.legacy[reference]
        except KeyError:
            raise SecretNotFoundError() from None

    def delete(self, reference: SecretReference) -> None:
        self._maybe_fail("delete")
        if self.before_delete is not None:
            self.before_delete(reference)
        self._items.pop(reference, None)
        self.written_at.pop(reference, None)
        if self.legacy_access:
            self.legacy.pop(reference, None)
            self.legacy_written_at.pop(reference, None)

    def delete_owned(self, reference: SecretReference) -> None:
        self._maybe_fail("delete")
        if self.before_delete is not None:
            self.before_delete(reference)
        self._items.pop(reference, None)
        self.written_at.pop(reference, None)

    def contains(self, reference: SecretReference) -> bool:
        self._maybe_fail("contains")
        return reference in self._items or (self.legacy_access and reference in self.legacy)

    def list_references(self) -> SecretListing:
        self._maybe_fail("list")
        return SecretListing(
            references=tuple(StoredReference(ref, self.written_at.get(ref)) for ref in self._items),
            legacy=tuple(StoredReference(ref, self.legacy_written_at.get(ref)) for ref in self.legacy),
            unrecognized=self.unrecognized,
            legacy_access=self.legacy_access,
        )

    def references(self) -> set[SecretReference]:
        return set(self._items)


class SimulatedWindowsError(OSError):
    def __init__(self, code: int, detail: str) -> None:
        super().__init__(code, detail)
        self.winerror = code


class FakeWin32Cred:
    """A fake ``win32cred`` module: one Windows user's Credential Manager, shareable by many stores."""

    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_LOCAL_MACHINE = 2

    def __init__(self) -> None:
        self.items: dict[str, dict[str, object]] = {}
        self.fail_next: set[str] = set()
        self.last_write: dict[str, object] | None = None
        self.filters: list[str] = []

    def __repr__(self) -> str:
        return f"FakeWin32Cred(entries={len(self.items)})"

    def _fail(self, operation: str) -> None:
        if operation in self.fail_next:
            self.fail_next.remove(operation)
            raise SimulatedWindowsError(5, "backend failure with " + FAKE_BACKEND_CANARY)

    def CredWrite(self, credential: dict[str, object], flags: int) -> None:
        self._fail("write")
        assert flags == 0
        target = str(credential["TargetName"])
        credential = dict(credential)
        if isinstance(credential.get("CredentialBlob"), str):
            credential["CredentialBlob"] = credential["CredentialBlob"].encode("utf-16-le")
        # Windows reports LastWritten as a FILETIME (UTC); pywin32 may return it naive.
        credential["LastWritten"] = datetime.now(UTC).replace(tzinfo=None)
        self.items[target] = credential
        self.last_write = dict(credential)

    def CredRead(self, target: str, credential_type: int, flags: int) -> dict[str, object]:
        self._fail("read")
        assert credential_type == self.CRED_TYPE_GENERIC and flags == 0
        try:
            return dict(self.items[target])
        except KeyError:
            raise SimulatedWindowsError(1168, "not found") from None

    def CredEnumerate(self, filter_: str, flags: int) -> tuple[dict[str, object], ...]:
        self._fail("enumerate")
        assert flags == 0 and filter_.endswith("*")
        self.filters.append(filter_)
        prefix = filter_[:-1].lower()  # Credential Manager matches the filter case-insensitively
        found = tuple(dict(item) for target, item in self.items.items() if target.lower().startswith(prefix))
        if not found:
            raise SimulatedWindowsError(1168, "not found")
        return found

    def CredDelete(self, target: str, credential_type: int, flags: int) -> None:
        self._fail("delete")
        assert credential_type == self.CRED_TYPE_GENERIC and flags == 0
        try:
            del self.items[target]
        except KeyError:
            raise SimulatedWindowsError(1168, "not found") from None


class InMemoryOwnershipRegistry:
    """A fake per-user ownership registry (HKCU) shared by every installation in a test."""

    def __init__(self) -> None:
        import threading

        self.values: dict[str, str] = {}
        self._lock = threading.Lock()
        self.fail_next: set[str] = set()
        self.writes: list[str] = []

    def lock(self):
        from contextlib import contextmanager

        from app.ai.ownership import OwnershipRegistryError

        @contextmanager
        def held():
            if "lock" in self.fail_next:
                self.fail_next.discard("lock")
                raise OwnershipRegistryError()
            if not self._lock.acquire(timeout=10):
                raise OwnershipRegistryError()
            try:
                yield
            finally:
                self._lock.release()

        return held()

    def read(self, name: str) -> str | None:
        from app.ai.ownership import OwnershipRegistryError

        if "read" in self.fail_next:
            self.fail_next.discard("read")
            raise OwnershipRegistryError()
        return self.values.get(name)

    def write(self, name: str, value: str) -> None:
        from app.ai.ownership import OwnershipRegistryError

        if "write" in self.fail_next:
            self.fail_next.discard("write")
            raise OwnershipRegistryError()
        self.values[name] = value
        self.writes.append(name)
