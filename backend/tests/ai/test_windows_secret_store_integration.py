"""Opt-in test against Windows Credential Manager with throwaway credentials only."""

from __future__ import annotations

import hmac
import os
import sys
from uuid import uuid4

import pytest
from pydantic import SecretStr

from app.ai.secrets import (
    SecretLifecycle,
    SecretNotFoundError,
    SecretReference,
    WindowsCredentialManagerSecretStore,
)

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or os.environ.get("STUDIO_RUN_WINDOWS_CREDENTIAL_INTEGRATION") != "1",
    reason="set STUDIO_RUN_WINDOWS_CREDENTIAL_INTEGRATION=1 on Windows to use Credential Manager",
)


def test_real_windows_credential_manager_round_trip_replace_and_delete():
    import win32cred

    namespace = uuid4().hex  # a throwaway installation namespace
    store = WindowsCredentialManagerSecretStore(namespace)
    lifecycle = SecretLifecycle(store)
    first = SecretStr("throwaway-wincred-first-" + os.urandom(16).hex())
    replacement = SecretStr("throwaway-wincred-replacement-" + os.urandom(16).hex())
    old_reference: SecretReference | None = None
    new_reference: SecretReference | None = None
    created: set[SecretReference] = set()

    try:
        old_reference = SecretReference.new("gemini")
        if store.contains(old_reference):
            pytest.fail("random credential reference unexpectedly already exists")
        with pytest.raises(SecretNotFoundError):
            lifecycle.get(old_reference)
        store.put(old_reference, first)
        created.add(old_reference)

        fetched = lifecycle.get(old_reference).get_secret_value()
        if not hmac.compare_digest(fetched, first.get_secret_value()):
            raise AssertionError("Windows credential round trip failed")
        assert store.contains(old_reference)
        actual = win32cred.CredRead(old_reference.target_in(namespace), win32cred.CRED_TYPE_GENERIC, 0)
        if actual["Type"] != win32cred.CRED_TYPE_GENERIC:
            raise AssertionError("Windows credential type was not Generic")
        if actual["Persist"] != win32cred.CRED_PERSIST_LOCAL_MACHINE:
            raise AssertionError("Windows credential persistence policy did not match")

        def activate(_reference: SecretReference) -> bool:
            return True  # Exercise lifecycle ordering without SQLite metadata in Batch 2.

        new_reference = lifecycle.replace(old_reference, replacement, activate_reference=activate)
        created.add(new_reference)
        assert not store.contains(old_reference)
        fetched_replacement = lifecycle.get(new_reference).get_secret_value()
        if not hmac.compare_digest(fetched_replacement, replacement.get_secret_value()):
            raise AssertionError("Windows credential replacement failed")
        assert store.contains(new_reference)
        lifecycle.delete(new_reference)
        created.discard(new_reference)
        assert not store.contains(new_reference)
    finally:
        for reference in created:
            # References were generated here and confirmed absent before the first write.
            store.delete(reference)


def test_real_windows_credential_manager_lists_throwaway_references():
    """Enumeration finds exactly the throwaway targets written here, with a UTC write time and no value."""
    from datetime import UTC, datetime, timedelta

    store = WindowsCredentialManagerSecretStore(uuid4().hex)  # a throwaway installation namespace
    other = WindowsCredentialManagerSecretStore(uuid4().hex)
    value = "throwaway-wincred-enumerate-" + os.urandom(16).hex()
    references = [SecretReference.new("gemini"), SecretReference.new("openrouter")]
    created: set[SecretReference] = set()
    try:
        for reference in references:
            if store.contains(reference):
                pytest.fail("random credential reference unexpectedly already exists")
            store.put(reference, SecretStr(value))
            created.add(reference)
        listing = store.list_references()
        found = {item.reference: item.last_written_at for item in listing.references}
        assert set(found) == set(references)  # only this throwaway namespace is listed
        assert not other.list_references().references  # another namespace sees none of them
        other.delete_owned(references[0])
        assert store.contains(references[0])
        now = datetime.now(UTC)
        for reference in references:
            written = found[reference]
            assert written is not None and written.tzinfo is not None
            # A local-time misreading would be off by the UTC offset; allow only clock jitter.
            assert abs(now - written) < timedelta(minutes=2)
        if value in repr(listing):
            raise AssertionError("a credential value appeared in the listing")
        for reference in references:
            store.delete(reference)
            created.discard(reference)
        remaining = {item.reference for item in store.list_references().references}
        assert not set(references) & remaining
    finally:
        for reference in created:
            store.delete(reference)
