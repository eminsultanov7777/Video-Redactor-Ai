"""Opt-in: the real HKCU ownership registry, named mutex and Credential Manager, with throwaway data.

Uses a temporary registry key (``HKCU\\Software\\GTA6MediaStudio-test-<random>``) and a temporary
mutex name, never the production ones, and only throwaway credential values. Everything created is
removed afterwards.
"""

from __future__ import annotations

import os
import shutil
import sys
import threading
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from app.ai.adapters.gemini import GeminiAdapter
from app.ai.ownership import (
    CredentialOwnership,
    CredentialOwnershipError,
    OwnershipRegistryError,
    OwnershipStatus,
    WindowsOwnershipRegistry,
)
from app.ai.service import create_ai_runtime
from app.db.engine import Database
from app.db.schema import ensure_database

pytestmark = [
    pytest.mark.skipif(
        sys.platform != "win32" or os.environ.get("STUDIO_RUN_WINDOWS_CREDENTIAL_INTEGRATION") != "1",
        reason="set STUDIO_RUN_WINDOWS_CREDENTIAL_INTEGRATION=1 on Windows to use HKCU and Credential Manager",
    ),
    pytest.mark.real_ownership_registry,
]


@pytest.fixture
def temporary_registry():
    import winreg

    suffix = uuid4().hex
    parent = rf"Software\GTA6MediaStudio-test-{suffix}"
    key_path = parent + r"\CredentialOwnership"
    mutex = rf"Local\GTA6MediaStudio.test.{suffix}"
    yield (lambda: WindowsOwnershipRegistry(key_path, mutex)), key_path
    for path in (key_path, parent):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
        except FileNotFoundError:
            pass


def _database(root):
    (root / "db").mkdir(parents=True, exist_ok=True)
    ensure_database(root / "db" / "studio.sqlite")
    return Database(root / "db" / "studio.sqlite")


def test_real_registry_records_reads_and_rejects_wrong_value_types(temporary_registry):
    import winreg

    factory, key_path = temporary_registry
    registry = factory()
    assert registry.read("missing") is None
    with registry.lock():
        registry.write("name", '{"v": 1, "root": "c:\\\\x"}')
    assert registry.read("name") == '{"v": 1, "root": "c:\\\\x"}'
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "number", 0, winreg.REG_DWORD, 7)
    with pytest.raises(OwnershipRegistryError):
        registry.read("number")


def test_real_mutex_serializes_simultaneous_registrations(temporary_registry, tmp_path):
    factory, _key = temporary_registry
    root = tmp_path / "standard"
    _database(root).dispose()
    databases = [Database(root / "db" / "studio.sqlite") for _ in range(5)]
    results = []
    barrier = threading.Barrier(len(databases))

    def run(database):
        barrier.wait()
        results.append(CredentialOwnership(database, root, factory, standard_root=root).resolve())

    threads = [threading.Thread(target=run, args=(database,)) for database in databases]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    for database in databases:
        database.dispose()
    assert {access.status for access in results} == {OwnershipStatus.OWNED}
    assert len({access.namespace for access in results}) == 1


def test_real_copy_is_isolated_from_the_original(temporary_registry, tmp_path):
    factory, _key = temporary_registry
    standard = tmp_path / "standard"
    adapters = {"gemini": GeminiAdapter(transport=httpx.MockTransport(lambda request: httpx.Response(500)))}
    original_db = _database(standard)
    original = create_ai_runtime(original_db, adapters=adapters, data_root=standard, standard_root=standard,
                                 ownership_registry_factory=factory)
    copy_db = None
    original_key = "throwaway-ownership-original-" + os.urandom(12).hex()
    copy_key = "throwaway-ownership-copy-" + os.urandom(12).hex()
    try:
        original.admin.set_provider_enabled("gemini", True)
        original.admin.set_key("gemini", SecretStr(original_key))
        original_db.dispose()
        shutil.copytree(standard / "db", tmp_path / "copy" / "db")
        original_db = Database(standard / "db" / "studio.sqlite")
        original = create_ai_runtime(original_db, adapters=adapters, data_root=standard, standard_root=standard,
                                     ownership_registry_factory=factory)
        copy_db = Database(tmp_path / "copy" / "db" / "studio.sqlite")
        copy = create_ai_runtime(copy_db, adapters=adapters, data_root=tmp_path / "copy", standard_root=standard,
                                 ownership_registry_factory=factory)

        assert copy.ownership.resolve().status is OwnershipStatus.FOREIGN
        with pytest.raises(CredentialOwnershipError):
            copy.gateway.secret_store()
        copy.admin.register_independent_installation()
        copy.admin.set_key("gemini", SecretStr(copy_key))

        from app.db.models import AIProvider
        from app.ai.secrets import SecretReference
        from uuid import UUID

        def configured(database):
            with database.read() as session:
                return SecretReference(provider_id="gemini",
                                       opaque_id=UUID(hex=session.get(AIProvider, "gemini").secret_ref))

        if original.gateway.secret_store().get(configured(original_db)).get_secret_value() != original_key:
            raise AssertionError("the original's credential changed")
        if copy.gateway.secret_store().get(configured(copy_db)).get_secret_value() != copy_key:
            raise AssertionError("the copy's credential was not stored in its own namespace")
        assert len(copy.gateway.secret_store().list_references().references) == 1
    finally:
        for runtime, database in ((original, original_db), (locals().get("copy"), copy_db)):
            if runtime is not None and database is not None:
                try:
                    runtime.admin.delete_key("gemini")  # removes only that installation's throwaway credential
                except Exception:
                    pass
                database.dispose()
