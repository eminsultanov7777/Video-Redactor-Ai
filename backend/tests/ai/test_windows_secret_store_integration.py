"""Opt-in test against Windows Credential Manager with throwaway credentials only."""

from __future__ import annotations

import hmac
import os
import sys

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

    store = WindowsCredentialManagerSecretStore()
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
        actual = win32cred.CredRead(old_reference.target_name, win32cred.CRED_TYPE_GENERIC, 0)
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
