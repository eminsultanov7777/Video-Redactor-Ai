"""Test-only SecretStore fake. Never imported by production application modules."""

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


class InMemorySecretStore:
    """Portable fake with deterministic failure injection and masked repr.

    ``written_at`` records when each credential was written (``clock()``, UTC); tests may change
    it to simulate old credentials. ``unrecognized`` simulates foreign targets under the prefix.
    """

    def __init__(self) -> None:
        self._items: dict[SecretReference, SecretStr] = {}
        self._fail_next: set[str] = set()
        self.written_at: dict[SecretReference, datetime | None] = {}
        self.unrecognized = 0
        self.clock = lambda: datetime.now(UTC)
        #: Called with the reference just before ``delete`` removes it (to simulate races).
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

    def get(self, reference: SecretReference) -> SecretStr:
        self._maybe_fail("get")
        try:
            return self._items[reference]
        except KeyError:
            raise SecretNotFoundError() from None

    def delete(self, reference: SecretReference) -> None:
        self._maybe_fail("delete")
        if self.before_delete is not None:
            self.before_delete(reference)
        self._items.pop(reference, None)
        self.written_at.pop(reference, None)

    def contains(self, reference: SecretReference) -> bool:
        self._maybe_fail("contains")
        return reference in self._items

    def list_references(self) -> SecretListing:
        self._maybe_fail("list")
        return SecretListing(
            references=tuple(StoredReference(ref, self.written_at.get(ref)) for ref in self._items),
            unrecognized=self.unrecognized,
        )

    def references(self) -> set[SecretReference]:
        return set(self._items)
