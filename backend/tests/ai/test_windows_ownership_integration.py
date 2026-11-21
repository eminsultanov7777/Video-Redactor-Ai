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
    MUTEX_PREFIX,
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
    yield (lambda: WindowsOwnershipRegistry(key_path, f".test-{suffix}")), key_path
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


# --------------------------------------------------------------------------- separate processes (P1 fix)

HARNESS = "tests.manual.cross_session_ownership_harness"
BACKEND = __import__("pathlib").Path(__file__).resolve().parents[2]


def _harness(*args, timeout=90):
    import json
    import subprocess

    completed = subprocess.run([sys.executable, "-m", HARNESS, *args], cwd=BACKEND, capture_output=True,
                               text=True, timeout=timeout)
    assert completed.returncode == 0, completed.stderr[-2000:]
    return json.loads(completed.stdout.strip().splitlines()[-1])


def test_a_lock_held_by_another_process_blocks_with_the_global_mutex(tmp_path):
    import subprocess
    import time

    suffix = f".test-{uuid4().hex}"
    ready = tmp_path / "ready"
    holder = subprocess.Popen([sys.executable, "-m", HARNESS, "hold", "--seconds", "8", "--out", str(tmp_path),
                               "--ready", str(ready), "--suffix", suffix], cwd=BACKEND)
    try:
        deadline = time.monotonic() + 30
        while not ready.exists():
            assert time.monotonic() < deadline and holder.poll() is None, "holder did not acquire the lock"
            time.sleep(0.05)
        probe = _harness("probe", "--out", str(tmp_path), "--timeout-ms", "1500", "--suffix", suffix)
    finally:
        holder.wait(30)
    import json

    from tests.manual.cross_session_ownership_harness import FAIL, evaluate

    held = json.loads((tmp_path / "hold.json").read_text(encoding="utf-8"))
    ended = json.loads((tmp_path / "hold_end.json").read_text(encoding="utf-8"))
    assert held["global"]["name"].startswith(MUTEX_PREFIX) and held["global"]["name"] == probe["global"]["name"]
    assert held["global"]["name"].startswith("Global\\") and held["local"]["name"].startswith("Local\\")
    # Only a real timeout of about the configured length counts as blocking.
    assert probe["global"]["outcome"] == "timeout" and probe["global"]["waited_seconds"] >= 1.35
    assert probe["global"]["win32_error"] is None
    # Same session: the identically named Local mutex is the holder's object, so it blocks too.
    assert probe["local"]["outcome"] == "timeout"
    assert ended["clean_release"] is True
    result, reasons = evaluate(held, ended, probe, global_timeout_ms=1500)
    assert result == FAIL and any("same logon session" in reason for reason in reasons)  # never a false PASS
    print(f"session ids: holder={held['session_id']} probe={probe['session_id']} (same session, separate processes)")
    after = _harness("probe", "--out", str(tmp_path), "--timeout-ms", "1500", "--suffix", suffix)
    assert after["global"]["outcome"] == "acquired" and after["local"]["outcome"] == "acquired"  # released


def _unconfirmed_copy(root, namespace):
    import json as _json

    from app.db.models import Setting, utc_now

    database = _database(root)
    with database.write() as session:
        session.add(Setting(key="ai.credential_namespace", value_json=_json.dumps(namespace), updated_at=utc_now()))
    database.dispose()


def test_two_processes_racing_for_one_namespace(temporary_registry, tmp_path):
    """Two processes confirm two copies of one unconfirmed namespace at the same instant: exactly one owns it.

    (The lock-sensitivity negative control runs deterministically with threads in test_ownership_lock.py;
    across processes the read-back verification can also catch an unlocked overwrite, so an unlocked
    process race is not a reliable control.)
    """
    locked = True
    import json
    import subprocess
    import time

    factory, key_path = temporary_registry
    suffix = factory().mutex_name.rsplit(".", 1)[-1]
    namespace = uuid4().hex
    roots = [tmp_path / "copy-a", tmp_path / "copy-b"]
    for root in roots:
        _unconfirmed_copy(root, namespace)
    start_at = time.time() + 20  # after both children finished importing the app
    processes = [subprocess.Popen(
        [sys.executable, "-m", HARNESS, "confirm", "--key", key_path, "--suffix", "." + suffix, "--root", str(root),
         "--standard", str(tmp_path / "no-standard"), "--start-at", str(start_at), "--delay", "1.5",
         *([] if locked else ["--unlocked"])],
        cwd=BACKEND, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for root in roots]
    results = []
    for process in processes:
        out, err = process.communicate(timeout=120)
        assert process.returncode == 0, err[-2000:]
        results.append(json.loads(out.strip().splitlines()[-1]))
    statuses = sorted(item["status"] for item in results)
    print(f"{'locked' if locked else 'unlocked'} race: {results}")
    assert len({item["pid"] for item in results}) == 2
    if locked:
        assert statuses == ["owned", "refused"]  # exactly one owner
        finals = []
        for root in roots:
            database = Database(root / "db" / "studio.sqlite")
            finals.append(CredentialOwnership(database, root, factory, standard_root=tmp_path / "no-standard")
                          .resolve().status)
            database.dispose()
        assert sorted(finals) == [OwnershipStatus.FOREIGN, OwnershipStatus.OWNED]


def test_cross_session_evidence_from_the_manual_harness():
    """Validates evidence produced by the manual harness in two separate logon sessions.

    Skipped unless STUDIO_CROSS_SESSION_EVIDENCE points at the harness output folder. It never
    claims cross-session verification on its own.
    """
    import json
    from pathlib import Path

    folder = os.environ.get("STUDIO_CROSS_SESSION_EVIDENCE")
    if not folder:
        pytest.skip("no cross-session evidence: run tests/manual/cross_session_ownership_harness.py in two sessions")
    from tests.manual.cross_session_ownership_harness import PASS, _load, evaluate

    result, reasons = evaluate(*(_load(Path(folder) / name) for name in ("hold.json", "hold_end.json", "probe.json")))
    assert result == PASS, reasons


# --------------------------------------------------------------------------- DACL read-back on real mutexes (P2)

def _real_mutex(name_suffix=None):
    import importlib

    from app.ai.ownership import GlobalUserMutex, user_mutex_name
    from app.storage.acl import current_user_sid

    sid = current_user_sid()
    name = user_mutex_name(sid, name_suffix or f".test-{uuid4().hex}")
    mutex = GlobalUserMutex(name, sid, win32event=importlib.import_module("win32event"),
                            win32api=importlib.import_module("win32api"),
                            win32security=importlib.import_module("win32security"), timeout_ms=2000)
    return mutex, name, sid


def _precreate(name, sddl):
    """Pre-create the named mutex with an arbitrary descriptor (as a same-user process could)."""
    import win32event
    import win32security

    attributes = win32security.SECURITY_ATTRIBUTES()
    attributes.SECURITY_DESCRIPTOR = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        sddl, win32security.SDDL_REVISION_1)
    attributes.bInheritHandle = False
    return win32event.CreateMutex(attributes, False, name)


def test_a_real_mutex_created_by_the_application_passes_read_back():
    mutex, _name, _sid = _real_mutex()
    with mutex.held():
        pass


@pytest.mark.parametrize("dacl, reason", [
    ("D:P(A;;GA;;;{sid})(A;;GA;;;SY)(A;;GA;;;WD)", "unexpected number of ACEs"),        # broader: + Everyone
    ("D:P(A;;GA;;;{sid})(A;;GA;;;AU)", "unexpected trustee"),                          # Authenticated Users
    ("D:P(A;;GA;;;{sid})(A;;GR;;;SY)", "unexpected access mask"),                      # narrower SYSTEM access
    ("D:(A;;GA;;;{sid})(A;;GA;;;SY)", "DACL is not protected from inheritance"),       # unprotected
    ("D:P(A;;GA;;;{sid})", "unexpected number of ACEs"),                               # SYSTEM missing
    ("D:NO_ACCESS_CONTROL", "no DACL"),                                               # NULL DACL (everyone)
])
def test_a_precreated_real_mutex_with_an_unexpected_dacl_is_rejected(dacl, reason):
    import win32api

    from app.ai.ownership import OwnershipRegistryError

    mutex, name, sid = _real_mutex()
    existing = _precreate(name, f"O:{sid}" + dacl.format(sid=sid))
    try:
        assert mutex.descriptor_problem(existing) == reason
        with pytest.raises(OwnershipRegistryError):
            with mutex.held():
                pytest.fail("the protected section must not run")
    finally:
        win32api.CloseHandle(existing)
    with mutex.held():  # once the bad object is gone, the application creates a correct one
        pass
