"""Canonical installation ownership of AI credentials (Batch 8.4 security remediation).

Installations are real data roots with their own SQLite databases. They share one fake Windows
Credential Manager (``FakeWin32Cred``) and one fake per-user ownership registry (the autouse
``no_real_ownership_registry`` fixture), exactly as two data folders of one Windows user would.
No real credential, registry key or network service is touched.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import shutil
import threading
import time
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

import app.ai.secrets as secrets_module
from app.ai.admin import AdminError, AdminErrorKind
from app.ai.adapters.gemini import GeminiAdapter
from app.ai.adapters.openrouter import OpenRouterAdapter
from app.ai.credentials import delete_unused_credentials
from app.ai.ownership import (
    LEGACY_RECORD,
    NAMESPACE_SETTING,
    CredentialOwnership,
    CredentialOwnershipError,
    OwnershipActionError,
    OwnershipStatus,
    canonical_root,
    read_namespace,
)
from app.ai.secrets import SecretNotFoundError, SecretReference, WindowsCredentialManagerSecretStore
from app.ai.service import create_ai_runtime
from app.db.engine import Database
from app.db.models import AIProvider, utc_now
from app.db.schema import ensure_database
from app.jobs.catalog import default_registry
from app.jobs.queue import JobQueue
from app.jobs.runtime import JobRunner
from app.main import create_app
from tests.ai.fakes import FakeWin32Cred

KEY_A = "test-only-original-key-0a11"
KEY_B = "test-only-copy-key-0b22"
LEGACY_KEY = "test-only-legacy-key-0c33"
BASE = "http://127.0.0.1:8765"


@pytest.fixture
def wincred(monkeypatch) -> FakeWin32Cred:
    api = FakeWin32Cred()
    monkeypatch.setattr(secrets_module.sys, "platform", "win32")
    original_import = importlib.import_module
    monkeypatch.setattr(secrets_module.importlib, "import_module",
                        lambda name, *a, **k: api if name == "win32cred" else original_import(name, *a, **k))
    return api


@pytest.fixture
def standard(tmp_path) -> Path:
    """Stands in for %LOCALAPPDATA%\\GTA6MediaStudio in these tests."""
    return tmp_path / "LocalAppData" / "GTA6MediaStudio"


def _adapters():
    transport = httpx.MockTransport(lambda request: httpx.Response(500))
    return {"gemini": GeminiAdapter(transport=transport), "openrouter": OpenRouterAdapter(transport=transport)}


def _builder(namespace, *, legacy_access):
    return WindowsCredentialManagerSecretStore(namespace, legacy_access=legacy_access)


class Installation:
    """One data root with its own database and production-shaped AI runtime."""

    def __init__(self, root: Path, standard: Path) -> None:
        self.root, self.standard = root, standard
        (root / "db").mkdir(parents=True, exist_ok=True)
        ensure_database(root / "db" / "studio.sqlite")
        self.database = Database(root / "db" / "studio.sqlite")
        self.runtime = create_ai_runtime(self.database, adapters=_adapters(), data_root=root,
                                         standard_root=standard, secret_store_builder=_builder)
        self.admin = self.runtime.admin

    @property
    def ownership(self) -> CredentialOwnership:
        return self.runtime.ownership

    def access(self):
        return self.ownership.resolve()

    def store(self):
        return self.runtime.gateway.secret_store()

    def secret_ref(self, provider_id="gemini"):
        with self.database.read() as session:
            row = session.get(AIProvider, provider_id)
            return row.secret_ref if row else None

    def reference(self, provider_id="gemini") -> SecretReference:
        return SecretReference(provider_id=provider_id, opaque_id=UUID(hex=self.secret_ref(provider_id)))

    def close(self) -> None:
        self.database.dispose()


@pytest.fixture
def installations():
    opened: list[Installation] = []

    def open_(root: Path, standard: Path) -> Installation:
        installation = Installation(root, standard)
        opened.append(installation)
        return installation

    yield open_
    for installation in opened:
        installation.close()


def copy_data_root(source: Installation, destination: Path) -> None:
    """Copy a data folder the way a user would (database closed, files copied)."""
    source.close()
    shutil.copytree(source.root / "db", destination / "db")


def seed_previous_version(root: Path, api: FakeWin32Cred, *, namespace: str | None) -> dict[str, SecretReference]:
    """A database written by an earlier version: v2 key under ``namespace`` (if any) and a v1 key."""
    (root / "db").mkdir(parents=True, exist_ok=True)
    ensure_database(root / "db" / "studio.sqlite")
    database = Database(root / "db" / "studio.sqlite")
    refs = {"openrouter": SecretReference.new("openrouter")}
    legacy = refs["openrouter"]
    api.items[legacy.legacy_target_name] = {
        "TargetName": legacy.legacy_target_name, "Type": api.CRED_TYPE_GENERIC,
        "CredentialBlob": LEGACY_KEY.encode("utf-16-le"), "LastWritten": None,
    }
    now = utc_now()
    with database.write() as session:
        if namespace is not None:
            refs["gemini"] = SecretReference.new("gemini")
            target = refs["gemini"].target_in(namespace)
            api.items[target] = {"TargetName": target, "Type": api.CRED_TYPE_GENERIC,
                                 "CredentialBlob": KEY_A.encode("utf-16-le"), "LastWritten": None}
            from app.db.models import Setting

            session.add(Setting(key=NAMESPACE_SETTING, value_json=json.dumps(namespace), updated_at=now))
        for provider_id, reference in refs.items():
            session.add(AIProvider(id=provider_id, enabled=1, config_json="{}", created_at=now, updated_at=now,
                                   secret_ref=reference.opaque_id.hex, key_updated_at=now))
    database.dispose()
    return refs


def expect_locked(callable_, *args):
    with pytest.raises(AdminError) as raised:
        callable_(*args)
    assert raised.value.kind is AdminErrorKind.CONFLICT
    assert "ownership" in raised.value.message


NS = "aaaaaaaabbbbbbbbccccccccdddddddd"



@pytest.fixture(autouse=True)
def credential_cleanup_enabled(monkeypatch):
    """These tests exercise cleanup, which is disabled by default until its release gate passes."""
    monkeypatch.setenv("STUDIO_ENABLE_CREDENTIAL_CLEANUP", "1")

# --------------------------------------------------------------------------- 1. standard upgrade

def test_existing_standard_installation_keeps_namespace_and_keys_after_upgrade(
        wincred, standard, installations, no_real_ownership_registry):
    refs = seed_previous_version(standard, wincred, namespace=NS)
    original = installations(standard, standard)
    access = original.access()
    assert access.status is OwnershipStatus.OWNED and access.namespace == NS and access.legacy_access
    store = original.store()
    assert store.get(refs["gemini"]).get_secret_value() == KEY_A          # v2 key, no re-entry
    assert store.get(refs["openrouter"]).get_secret_value() == LEGACY_KEY  # legacy v1 key, no re-entry
    report = {item.provider_id: item for item in original.admin.credential_report().providers}
    assert report["gemini"].active == "present" and report["openrouter"].active == "present"
    assert report["openrouter"].active_legacy
    root = canonical_root(standard)
    assert json.loads(no_real_ownership_registry.values[NS])["root"] == root
    assert json.loads(no_real_ownership_registry.values[LEGACY_RECORD])["root"] == root
    assert all(KEY_A not in value and LEGACY_KEY not in value for value in no_real_ownership_registry.values.values())


# --------------------------------------------------------------------------- 2/3. copies

def test_a_copy_started_before_the_original_never_claims_the_original_namespace(
        wincred, standard, tmp_path, installations, no_real_ownership_registry):
    refs = seed_previous_version(standard, wincred, namespace=NS)
    shutil.copytree(standard / "db", tmp_path / "copy" / "db")
    copy = installations(tmp_path / "copy", standard)

    access = copy.access()
    assert access.status is OwnershipStatus.UNCONFIRMED and access.can_confirm
    with pytest.raises(OwnershipActionError, match="copy"):
        copy.ownership.confirm_original()        # the standard database uses the same namespace
    assert NS not in no_real_ownership_registry.values and LEGACY_RECORD not in no_real_ownership_registry.values
    with pytest.raises(CredentialOwnershipError):
        copy.store()
    expect_locked(copy.admin.set_key, "gemini", SecretStr(KEY_B))
    expect_locked(copy.admin.delete_key, "gemini")
    expect_locked(copy.admin.credential_report)
    expect_locked(copy.admin.ensure_cleanable, "gemini")

    original = installations(standard, standard)
    assert original.access().status is OwnershipStatus.OWNED
    assert original.store().get(refs["gemini"]).get_secret_value() == KEY_A
    later = copy.access()
    assert later.status is OwnershipStatus.FOREIGN and later.original_present and not later.can_transfer


def test_a_copy_started_after_the_original_is_foreign_and_locked(wincred, standard, tmp_path, installations):
    seed_previous_version(standard, wincred, namespace=NS)
    original = installations(standard, standard)
    assert original.access().status is OwnershipStatus.OWNED
    copy_data_root(original, tmp_path / "copy")
    copy = installations(tmp_path / "copy", standard)
    access = copy.access()
    assert access.status is OwnershipStatus.FOREIGN and access.can_register_independent and not access.can_confirm
    with pytest.raises(CredentialOwnershipError):
        copy.store()


# --------------------------------------------------------------------------- 4. concurrency

def test_concurrent_resolutions_of_one_installation_agree_on_one_namespace(standard, no_real_ownership_registry):
    (standard / "db").mkdir(parents=True)
    ensure_database(standard / "db" / "studio.sqlite")
    databases = [Database(standard / "db" / "studio.sqlite") for _ in range(6)]
    results, errors = [], []
    barrier = threading.Barrier(len(databases))

    def run(database):
        try:
            barrier.wait()
            results.append(CredentialOwnership(database, standard, standard_root=standard).resolve())
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(db,)) for db in databases]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    for database in databases:
        database.dispose()
    assert not errors
    assert {access.status for access in results} == {OwnershipStatus.OWNED}
    namespaces = {access.namespace for access in results}
    assert len(namespaces) == 1
    assert set(no_real_ownership_registry.values) == {namespaces.pop(), LEGACY_RECORD}


def test_concurrent_new_installations_get_distinct_owned_namespaces(tmp_path, standard):
    roots = [tmp_path / f"root{i}" for i in range(4)]
    databases = []
    for root in roots:
        (root / "db").mkdir(parents=True)
        ensure_database(root / "db" / "studio.sqlite")
        databases.append(Database(root / "db" / "studio.sqlite"))
    results = [None] * len(roots)

    def run(index):
        results[index] = CredentialOwnership(databases[index], roots[index], standard_root=standard).resolve()

    threads = [threading.Thread(target=run, args=(i,)) for i in range(len(roots))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    for database in databases:
        database.dispose()
    assert all(access.status is OwnershipStatus.OWNED for access in results)
    assert len({access.namespace for access in results}) == len(roots)


# --------------------------------------------------------------------------- 5-8. cross-installation operations

def test_a_copy_cannot_replace_remove_or_clean_the_originals_credentials(wincred, standard, tmp_path, installations):
    original = installations(standard, standard)
    original.admin.set_provider_enabled("gemini", True)
    original.admin.set_key("gemini", SecretStr(KEY_A))
    reference_a = original.reference()
    targets_before = set(wincred.items)
    copy_data_root(original, tmp_path / "copy")
    original = installations(standard, standard)
    copy = installations(tmp_path / "copy", standard)

    expect_locked(copy.admin.set_key, "gemini", SecretStr(KEY_B))      # 6. replacement
    expect_locked(copy.admin.delete_key, "gemini")                      # 7. removal
    expect_locked(copy.admin.ensure_cleanable, "gemini")                # 8. cleanup
    with pytest.raises(CredentialOwnershipError):
        delete_unused_credentials(copy.database, copy.store(), "gemini", job_id="x")
    assert set(wincred.items) == targets_before
    assert original.store().get(reference_a).get_secret_value() == KEY_A
    assert copy.secret_ref() == reference_a.opaque_id.hex  # nothing in the copy changed either


def test_after_independent_registration_two_databases_never_affect_each_other(
        wincred, standard, tmp_path, installations):
    original = installations(standard, standard)
    original.admin.set_provider_enabled("gemini", True)
    original.admin.set_key("gemini", SecretStr(KEY_A))
    copy_data_root(original, tmp_path / "copy")
    original = installations(standard, standard)
    copy = installations(tmp_path / "copy", standard)

    result = copy.admin.register_independent_installation()
    assert result.status is OwnershipStatus.OWNED and not result.legacy_access
    assert copy.secret_ref() is None                                  # keys must be added again
    assert copy.access().namespace != original.access().namespace
    copy.admin.set_key("gemini", SecretStr(KEY_B))
    assert copy.store().get(copy.reference()).get_secret_value() == KEY_B
    assert original.store().get(original.reference()).get_secret_value() == KEY_A

    original.admin.set_key("gemini", SecretStr("test-only-original-replacement-0a12"))  # A replaces its key
    assert copy.store().get(copy.reference()).get_secret_value() == KEY_B
    copy.admin.delete_key("gemini")                                                     # B removes its key
    assert original.store().get(original.reference()).get_secret_value() == "test-only-original-replacement-0a12"
    assert len(copy.store().list_references().references) == 0
    assert len(original.store().list_references().references) == 1


# --------------------------------------------------------------------------- 9. legacy v1

def test_legacy_credentials_belong_only_to_the_verified_original(wincred, standard, tmp_path, installations):
    # A pre-namespace database (v1 key only), copied to a custom folder before either starts.
    refs = seed_previous_version(standard, wincred, namespace=None)
    shutil.copytree(standard / "db", tmp_path / "copy" / "db")
    copy = installations(tmp_path / "copy", standard)
    access = copy.access()
    assert access.status is OwnershipStatus.OWNED  # a brand-new namespace is always safe to claim
    assert not access.legacy_access and not access.legacy_claimable  # the standard installation exists
    store = copy.store()
    legacy = refs["openrouter"]
    with pytest.raises(SecretNotFoundError):
        store.get(legacy)
    report = copy.admin.credential_report()
    assert {item.provider_id: item.active for item in report.providers}["openrouter"] == "missing"
    assert report.legacy_uncertain == 1
    copy.admin.delete_key("openrouter")                              # removes the copy's reference only
    assert legacy.legacy_target_name in wincred.items
    copy.admin.set_provider_enabled("openrouter", True)
    copy.admin.set_key("openrouter", SecretStr(KEY_B))             # the copy cannot overwrite the v1 key
    assert wincred.items[legacy.legacy_target_name]["CredentialBlob"] == LEGACY_KEY.encode("utf-16-le")

    original = installations(standard, standard)
    original_access = original.access()
    assert original_access.status is OwnershipStatus.OWNED and original_access.legacy_access
    assert original.store().get(legacy).get_secret_value() == LEGACY_KEY
    assert copy.access().legacy_access is False


# --------------------------------------------------------------------------- 10. custom location

def test_an_existing_custom_installation_keeps_its_credentials_after_explicit_confirmation(
        wincred, standard, tmp_path, installations, no_real_ownership_registry):
    custom = tmp_path / "D" / "Studio"
    refs = seed_previous_version(custom, wincred, namespace=NS)
    original = installations(custom, standard)
    access = original.access()
    assert access.status is OwnershipStatus.UNCONFIRMED and access.namespace == NS
    with pytest.raises(CredentialOwnershipError):
        original.store()
    assert NS not in no_real_ownership_registry.values   # never claimed silently

    confirmed = original.admin.confirm_credential_ownership()
    assert confirmed.status is OwnershipStatus.OWNED and confirmed.legacy_access  # no standard installation
    assert original.access().namespace == NS
    assert original.store().get(refs["gemini"]).get_secret_value() == KEY_A
    assert original.store().get(refs["openrouter"]).get_secret_value() == LEGACY_KEY

    # A second copy of that custom installation is now foreign and cannot confirm.
    shutil.copytree(custom / "db", tmp_path / "copy2" / "db")
    copy = installations(tmp_path / "copy2", standard)
    assert copy.access().status is OwnershipStatus.FOREIGN
    with pytest.raises(AdminError):
        copy.admin.confirm_credential_ownership()


def test_a_custom_installation_cannot_take_legacy_credentials_from_the_standard_one(
        wincred, standard, tmp_path, installations):
    seed_previous_version(standard, wincred, namespace=None)
    custom = installations(tmp_path / "custom", standard)
    access = custom.access()
    assert access.status is OwnershipStatus.OWNED and not access.legacy_claimable and not access.can_confirm
    with pytest.raises(AdminError):
        custom.admin.confirm_credential_ownership()


# --------------------------------------------------------------------------- 11. relocation, backup, restore

def test_a_moved_installation_requires_an_explicit_transfer(wincred, standard, tmp_path, installations):
    old_root, new_root = tmp_path / "old", tmp_path / "new"
    original = installations(old_root, standard)
    original.admin.set_provider_enabled("gemini", True)
    original.admin.set_key("gemini", SecretStr(KEY_A))
    reference = original.reference()
    copy_data_root(original, new_root)

    still_there = installations(new_root, standard)
    access = still_there.access()
    assert access.status is OwnershipStatus.FOREIGN and access.original_present and not access.can_transfer
    with pytest.raises(AdminError):
        still_there.admin.transfer_credential_ownership()

    shutil.rmtree(old_root / "db")  # the original folder was moved away
    access = still_there.access()
    assert access.status is OwnershipStatus.FOREIGN and access.can_transfer and not access.original_present
    with pytest.raises(CredentialOwnershipError):
        still_there.store()       # nothing happens until the user explicitly transfers
    moved = still_there.admin.transfer_credential_ownership()
    assert moved.status is OwnershipStatus.OWNED
    assert still_there.store().get(reference).get_secret_value() == KEY_A


def test_restoring_a_backup_in_place_keeps_ownership_but_elsewhere_does_not(
        wincred, standard, tmp_path, installations):
    original = installations(standard, standard)
    original.admin.set_provider_enabled("gemini", True)
    original.admin.set_key("gemini", SecretStr(KEY_A))
    reference = original.reference()
    original.close()
    backup = tmp_path / "backup" / "studio.sqlite"
    backup.parent.mkdir()
    shutil.copy2(standard / "db" / "studio.sqlite", backup)

    restored = installations(standard, standard)
    restored.admin.set_key("gemini", SecretStr(KEY_B))  # later change, then restore the backup in place
    restored.close()
    for suffix in ("-wal", "-shm"):
        Path(str(standard / "db" / "studio.sqlite") + suffix).unlink(missing_ok=True)
    shutil.copy2(backup, standard / "db" / "studio.sqlite")
    in_place = installations(standard, standard)
    assert in_place.access().status is OwnershipStatus.OWNED
    assert in_place.secret_ref() == reference.opaque_id.hex

    elsewhere_root = tmp_path / "restored-elsewhere"
    (elsewhere_root / "db").mkdir(parents=True)
    shutil.copy2(backup, elsewhere_root / "db" / "studio.sqlite")
    elsewhere = installations(elsewhere_root, standard)
    assert elsewhere.access().status is OwnershipStatus.FOREIGN


# --------------------------------------------------------------------------- 12. interrupted registration

def test_a_failed_registry_write_fails_closed_without_storing_a_namespace(
        standard, installations, no_real_ownership_registry):
    installation = installations(standard, standard)
    no_real_ownership_registry.fail_next.add("write")
    with pytest.raises(CredentialOwnershipError):
        installation.store()                      # the claim failed: no store, no namespace stored
    assert read_namespace(installation.database) is None
    no_real_ownership_registry.fail_next.add("write")
    assert installation.access().status is OwnershipStatus.INVALID
    assert read_namespace(installation.database) is None
    assert installation.access().status is OwnershipStatus.OWNED  # the next attempt completes normally


def test_an_unavailable_lock_fails_closed(standard, installations, no_real_ownership_registry):
    installation = installations(standard, standard)
    no_real_ownership_registry.fail_next.add("lock")
    assert installation.access().status is OwnershipStatus.INVALID


def test_an_interrupted_independent_registration_changes_nothing_and_can_be_retried(
        wincred, standard, tmp_path, installations, monkeypatch, no_real_ownership_registry):
    original = installations(standard, standard)
    original.admin.set_provider_enabled("gemini", True)
    original.admin.set_key("gemini", SecretStr(KEY_A))
    copy_data_root(original, tmp_path / "copy")
    copy = installations(tmp_path / "copy", standard)
    namespace_before, ref_before = read_namespace(copy.database), copy.secret_ref()

    real_write = copy.database.write
    calls = {"n": 0}

    def crash_once():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("simulated crash after the registry claim")
        return real_write()

    monkeypatch.setattr(copy.database, "write", crash_once)
    with pytest.raises(RuntimeError):
        copy.ownership.register_independent()
    assert read_namespace(copy.database) == namespace_before and copy.secret_ref() == ref_before
    assert copy.access().status is OwnershipStatus.FOREIGN  # still locked; the orphan claim is harmless
    assert copy.ownership.register_independent().status is OwnershipStatus.OWNED


def test_damaged_ownership_records_fail_closed(wincred, standard, installations, no_real_ownership_registry):
    seed_previous_version(standard, wincred, namespace=NS)
    no_real_ownership_registry.values[NS] = "{not json"
    installation = installations(standard, standard)
    access = installation.access()
    assert access.status is OwnershipStatus.INVALID and access.can_register_independent
    assert no_real_ownership_registry.values[NS] == "{not json"  # never repaired automatically
    with pytest.raises(CredentialOwnershipError):
        installation.store()

    no_real_ownership_registry.values[NS] = json.dumps({"v": 1, "root": canonical_root(standard)})
    no_real_ownership_registry.values[LEGACY_RECORD] = json.dumps({"v": 9, "root": "x"})
    access = installation.access()
    assert access.status is OwnershipStatus.OWNED and not access.legacy_access and not access.legacy_claimable


def test_a_data_root_through_a_link_is_rejected(tmp_path):
    from app.ai.ownership import OwnershipRegistryError

    with pytest.raises(OwnershipRegistryError):
        canonical_root(tmp_path / "does-not-exist")
    assert canonical_root(tmp_path) == canonical_root(Path(str(tmp_path).upper()))  # case differences


# --------------------------------------------------------------------------- 13. API and UI contract

@pytest.fixture
def custom_client(settings, tmp_path, wincred, standard):
    """The real app (custom data root) with a production-shaped AI runtime on fake Windows stores."""
    app = create_app(settings, frontend_dist=tmp_path / "no-dist")
    with TestClient(app, base_url=BASE) as client:
        def install(seed_namespace: str | None = None):
            if seed_namespace is not None:
                from app.db.models import Setting

                with app.state.database.write() as session:
                    session.add(Setting(key=NAMESPACE_SETTING, value_json=json.dumps(seed_namespace),
                                        updated_at=utc_now()))
            runtime = create_ai_runtime(app.state.database, adapters=_adapters(), data_root=app.state.layout.root,
                                        standard_root=standard, secret_store_builder=_builder)
            app.state.ai_runtime, app.state.ai_gateway = runtime, runtime.gateway
            return runtime

        token = client.get("/api/v1/session", headers={"Sec-Fetch-Site": "same-origin"}).json()["token"]
        client.headers["X-Studio-Token"] = token
        yield app, client, install


def test_unresolved_ownership_blocks_inventory_and_cleanup_and_reveals_no_identifier(custom_client):
    app, client, install = custom_client
    install(NS)
    ownership = client.get("/api/v1/ai/credentials/ownership")
    assert ownership.status_code == 200 and ownership.headers["cache-control"] == "no-store"
    body = ownership.json()
    assert body["status"] == "unconfirmed" and body["can_confirm"] and body["can_register_independent"]
    text = ownership.text
    assert NS not in text and "GTA6MediaStudio" not in text and str(app.state.layout.root) not in text
    assert "Software" not in text and "HKEY" not in text

    assert client.get("/api/v1/ai/credentials").status_code == 409
    response = client.post("/api/v1/ai/credentials/cleanup", json={"provider_id": "gemini", "confirm": True})
    assert response.status_code == 409 and "ownership" in response.json()["detail"]
    client.put("/api/v1/ai/providers/gemini", json={"enabled": True})
    assert client.put("/api/v1/ai/providers/gemini/key", json={"api_key": KEY_A}).status_code == 409


@pytest.mark.parametrize("path", ["confirm", "register-independent", "transfer"])
def test_ownership_actions_require_explicit_confirmation(custom_client, path):
    _app, client, install = custom_client
    install(NS)
    for body in ({}, {"confirm": False}, {"confirm": "yes"}, {"confirm": True, "extra": 1}):
        assert client.post(f"/api/v1/ai/credentials/ownership/{path}", json=body).status_code == 422
    assert client.get("/api/v1/ai/credentials/ownership").json()["status"] == "unconfirmed"


def test_confirming_through_the_api_unlocks_credentials(custom_client):
    _app, client, install = custom_client
    install(NS)
    response = client.post("/api/v1/ai/credentials/ownership/confirm", json={"confirm": True})
    assert response.status_code == 200 and response.json()["status"] == "owned"
    assert client.get("/api/v1/ai/credentials").status_code == 200
    assert client.post("/api/v1/ai/credentials/ownership/transfer", json={"confirm": True}).status_code == 409


def test_a_cleanup_job_in_a_locked_installation_fails_without_deleting(custom_client, settings, wincred):
    app, client, install = custom_client
    install(NS)
    queue = JobQueue(app.state.database, lease_seconds=settings.job_lease_seconds)
    job = default_registry(settings).enqueue(queue, "ai.credential_cleanup", {"provider_id": "gemini"})
    worker_runtime = install()  # the worker resolves ownership on its own
    runner = JobRunner(queue, default_registry(settings), app.state.layout, worker_id="w-locked", poll_seconds=0.01,
                       heartbeat_seconds=0.05, recover_seconds=0.1, ai_gateway=worker_runtime.gateway)

    async def main():
        stop = asyncio.Event()
        task = asyncio.create_task(runner.run(stop))
        deadline = time.monotonic() + 15
        try:
            while queue.get(job.id).status not in ("succeeded", "failed"):
                assert time.monotonic() < deadline
                await asyncio.sleep(0.02)
        finally:
            stop.set()
            await asyncio.wait_for(task, 10)

    asyncio.run(main())
    finished = queue.get(job.id)
    assert finished.status == "failed"
    assert finished.error_redacted == "CredentialCleanupFailed: AI credentials are locked: credential ownership is not resolved"
    assert wincred.items == {}
