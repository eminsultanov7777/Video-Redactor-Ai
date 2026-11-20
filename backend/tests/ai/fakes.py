"""Test-only SecretStore fake. Never imported by production application modules."""

from __future__ import annotations

from pydantic import SecretStr

from app.ai.secrets import (
    SecretNotFoundError,
    SecretReference,
    SecretStoreOperationError,
)


class InMemorySecretStore:
    """Portable fake with deterministic failure injection and masked repr."""

    def __init__(self) -> None:
        self._items: dict[SecretReference, SecretStr] = {}
        self._fail_next: set[str] = set()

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

    def get(self, reference: SecretReference) -> SecretStr:
        self._maybe_fail("get")
        try:
            return self._items[reference]
        except KeyError:
            raise SecretNotFoundError() from None

    def delete(self, reference: SecretReference) -> None:
        self._maybe_fail("delete")
        self._items.pop(reference, None)

    def contains(self, reference: SecretReference) -> bool:
        self._maybe_fail("contains")
        return reference in self._items
