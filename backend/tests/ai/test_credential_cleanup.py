"""M2 Batch 8.4: credential inventory and the explicit ``ai.credential_cleanup`` job.

The SecretStore is the in-memory fake; no Windows credential is touched here and no
provider request is made (the autouse ``no_real_network`` fixture refuses any).
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from datetime import timedelta
from uuid import UUID

import pytest

from app.ai.credentials import CLEANUP_MIN_AGE, credential_inventory, delete_unused_credentials
from app.ai.service import create_ai_runtime
from app.ai.secrets import SecretListing, SecretReference, SecretStoreUnavailableError, StoredReference
from app.db.models import utc_now
from app.jobs.catalog import default_registry
from app.jobs.queue import JobQueue
from app.jobs.runtime import JobRunner
from tests.ai.test_ai_management import (  # noqa: F401  (fixtures are used by name)
    KEY,
    KEY_2,
    app_client,
    client,
    configure,
    db_rows,
    everything_text,
    job_status,
    provider,
    run_worker,
    store,
)

OLD = CLEANUP_MIN_AGE + timedelta(minutes=1)
ORPHAN_CANARY = "orphaned-credential-canary-84c1"


def active_ref(app, provider_id="gemini") -> str | None:
    return db_rows(app, "SELECT secret_ref FROM ai_providers WHERE id = ?", provider_id)[0][0]


def active_reference(app, provider_id="gemini") -> SecretReference:
    return SecretReference(provider_id=provider_id, opaque_id=UUID(hex=active_ref(app, provider_id)))


def add_credential(store, provider_id="gemini", *, age=OLD, value=ORPHAN_CANARY) -> SecretReference:
    from pydantic import SecretStr

    reference = SecretReference.new(provider_id)
    store.put(reference, SecretStr(value))
    store.written_at[reference] = None if age is None else utc_now() - age
    return reference


def make_old(store, reference):
    store.written_at[reference] = utc_now() - OLD


def report(client):
    response = client.get("/api/v1/ai/credentials")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    body = response.json()
    return body, {item["provider_id"]: item for item in body["providers"]}


def start_cleanup(client, provider_id="gemini"):
    response = client.post("/api/v1/ai/credentials/cleanup", json={"provider_id": provider_id, "confirm": True})
    assert response.status_code == 202, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()["job_id"]


def run_cleanup(app, settings, provider, store, client, provider_id="gemini"):
    job_id = start_cleanup(client, provider_id)
    run_worker(app, settings, provider, store,
               lambda: job_status(app, job_id) in ("succeeded", "failed", "cancelled"))
    return job_id


def job_row(app, job_id):
    status, result, error = db_rows(app, "SELECT status, result_json, error_redacted FROM jobs WHERE id = ?",
                                    job_id)[0]
    return status, json.loads(result) if result else None, error


def job_logs(app, job_id) -> str:
    return " ".join(row[0] for row in db_rows(app, "SELECT message_redacted FROM job_logs WHERE job_id = ?", job_id))


def assert_no_identifiers(text: str, store) -> None:
    for reference in store.references():
        assert reference.opaque_id.hex not in text and str(reference.opaque_id) not in text
        assert reference.legacy_target_name not in text
    for secret in (KEY, KEY_2, ORPHAN_CANARY):
        assert secret not in text
    assert "GTA6MediaStudio:ai:" not in text



@pytest.fixture(autouse=True)
def credential_cleanup_enabled(monkeypatch):
    """These tests exercise cleanup, which is disabled by default until its release gate passes."""
    monkeypatch.setenv("STUDIO_ENABLE_CREDENTIAL_CLEANUP", "1")

# --------------------------------------------------------------------------- report (read-only)

def test_report_without_keys_is_empty_and_reveals_nothing(client, store):
    body, providers = report(client)
    assert set(providers) == {"gemini", "openrouter"}
    assert all(item == {"provider_id": pid, "active": "none", "active_legacy": False, "unused": 0,
                        "unused_recent": 0, "unused_unknown_time": 0, "unused_cleanable": 0,
                        "oldest_unused_written_at": None} for pid, item in providers.items())
    assert body["unregistered_provider"] == 0 and body["unrecognized"] == 0 and body["legacy_uncertain"] == 0


def test_report_counts_active_unused_missing_unregistered_and_unrecognized(app_client, store):
    app, client = app_client
    configure(client)
    old_orphan = add_credential(store)
    add_credential(store, age=timedelta(minutes=1))           # recent
    add_credential(store, age=None)                            # unknown write time
    add_credential(store, "openrouter")                        # provider without a configured key
    add_credential(store, "anthropic")                         # not registered by this installation
    store.unrecognized = 2
    before = store.references()

    body, providers = report(client)
    assert providers["gemini"]["active"] == "present"
    assert providers["gemini"]["unused"] == 3 and providers["gemini"]["unused_recent"] == 1
    assert providers["gemini"]["unused_unknown_time"] == 1 and providers["gemini"]["unused_cleanable"] == 1
    assert providers["gemini"]["oldest_unused_written_at"] is not None
    assert providers["openrouter"] == {**providers["openrouter"], "active": "none", "unused": 1, "unused_recent": 0,
                                       "unused_cleanable": 1}
    assert body["unregistered_provider"] == 1 and body["unrecognized"] == 2
    assert store.references() == before                       # discovery never deletes
    assert old_orphan in store.references()
    assert_no_identifiers(json.dumps(body), store)


def test_report_shows_a_configured_key_whose_credential_is_missing(app_client, store):
    app, client = app_client
    configure(client)
    store.delete(active_reference(app))
    _body, providers = report(client)
    assert providers["gemini"]["active"] == "missing" and providers["gemini"]["unused"] == 0
    assert active_ref(app) is not None  # reported, not repaired


def test_failed_old_credential_deletion_shows_up_as_unused(app_client, store):
    app, client = app_client
    configure(client)
    store.fail_next("delete")  # the replacement activates, but the previous credential stays behind
    assert client.put("/api/v1/ai/providers/gemini/key", json={"api_key": KEY_2}).status_code == 200
    _body, providers = report(client)
    assert providers["gemini"] == {**providers["gemini"], "active": "present", "unused": 1, "unused_recent": 1}


def test_report_fails_closed_when_the_store_is_unavailable_or_broken(app_client, store):
    app, client = app_client

    def unavailable():
        raise SecretStoreUnavailableError()

    original = app.state.ai_runtime.admin._secret_store
    app.state.ai_runtime.admin._secret_store = unavailable
    response = client.get("/api/v1/ai/credentials")
    assert response.status_code == 503
    assert response.json() == {"detail": "the OS credential store is unavailable"}
    app.state.ai_runtime.admin._secret_store = original

    store.fail_next("list")
    response = client.get("/api/v1/ai/credentials")
    assert response.status_code == 500
    assert response.json() == {"detail": "the OS credential store operation failed"}


def test_inventory_never_matches_another_providers_reference_by_opaque_id(app_client):
    app, client = app_client
    configure(client)
    shared = UUID(hex=active_ref(app))
    listing = SecretListing(references=(
        StoredReference(SecretReference(provider_id="openrouter", opaque_id=shared), utc_now() - OLD),
    ), legacy=(), unrecognized=0)
    inventory = credential_inventory(app.state.database, listing, ["gemini", "openrouter"])
    by_id = {item.provider_id: item for item in inventory.providers}
    assert by_id["gemini"].active == "missing" and by_id["openrouter"].unused == 1


# --------------------------------------------------------------------------- cleanup request

@pytest.mark.parametrize("body,expected", [
    ({"provider_id": "gemini"}, 422),
    ({"provider_id": "gemini", "confirm": False}, 422),
    ({"provider_id": "gemini", "confirm": "yes"}, 422),
    ({"provider_id": "gemini", "confirm": True, "extra": 1}, 422),
    ({"provider_id": "anthropic", "confirm": True}, 404),
    ({"provider_id": "Bad..Id", "confirm": True}, 422),
])
def test_cleanup_requires_explicit_confirmation_and_a_registered_provider(app_client, store, body, expected):
    app, client = app_client
    response = client.post("/api/v1/ai/credentials/cleanup", json=body)
    assert response.status_code == expected
    assert db_rows(app, "SELECT COUNT(*) FROM jobs")[0][0] == 0


def test_cleanup_job_is_not_startable_through_the_generic_jobs_endpoint(client):
    response = client.post("/api/v1/jobs", json={"type": "ai.credential_cleanup", "payload": {"provider_id": "gemini"}})
    assert response.status_code in (403, 404, 422)


# --------------------------------------------------------------------------- cleanup job

def test_cleanup_deletes_only_old_unused_credentials_of_that_provider(app_client, settings, provider, store):
    app, client = app_client
    configure(client)
    configure(client, "openrouter", KEY_2)
    active = active_reference(app)
    make_old(store, active)                                    # old, but active: never deleted
    old_orphans = {add_credential(store), add_credential(store)}
    recent = add_credential(store, age=timedelta(minutes=2))
    unknown_time = add_credential(store, age=None)
    other_provider = add_credential(store, "openrouter")
    unregistered = add_credential(store, "anthropic")

    job_id = run_cleanup(app, settings, provider, store, client)
    status, result, error = job_row(app, job_id)
    assert status == "succeeded", error
    assert result == {"provider_id": "gemini", "deleted": 2, "skipped_recent": 1, "skipped_unknown_time": 1,
                      "skipped_active": 1, "failed": 0}
    remaining = store.references()
    assert not old_orphans & remaining
    assert {active, recent, unknown_time, other_provider, unregistered} <= remaining
    assert active_ref(app) == active.opaque_id.hex
    logs = job_logs(app, job_id)
    assert "removed 2 unused credential(s)" in logs
    assert_no_identifiers(logs + json.dumps(result) + (error or ""), store)
    for reference in old_orphans:
        assert reference.opaque_id.hex not in logs + everything_text(app)

    # Idempotent: a second run finds nothing old enough to delete and changes nothing.
    before = store.references()
    second = run_cleanup(app, settings, provider, store, client)
    assert job_row(app, second)[1] == {"provider_id": "gemini", "deleted": 0, "skipped_recent": 1,
                                       "skipped_unknown_time": 1, "skipped_active": 1, "failed": 0}
    assert store.references() == before


def test_cleanup_keeps_a_credential_the_store_could_not_delete(app_client, settings, provider, store):
    app, client = app_client
    configure(client)
    orphan = add_credential(store)
    store.fail_next("delete")
    job_id = run_cleanup(app, settings, provider, store, client)
    status, result, _ = job_row(app, job_id)
    assert status == "succeeded" and result["failed"] == 1 and result["deleted"] == 0
    assert orphan in store.references()
    # Running it again resolves it.
    run_cleanup(app, settings, provider, store, client)
    assert orphan not in store.references()


def test_cleanup_fails_safely_when_the_store_cannot_be_listed(app_client, settings, provider, store):
    app, client = app_client
    configure(client)
    orphan = add_credential(store)
    store.fail_next("list")
    job_id = run_cleanup(app, settings, provider, store, client)
    status, result, error = job_row(app, job_id)
    assert status == "failed" and result is None
    assert error == "CredentialCleanupFailed: the OS credential store operation failed"
    assert orphan in store.references()


def test_cleanup_with_an_unavailable_store_fails_without_deleting(app_client, settings, provider, store):
    app, client = app_client
    configure(client)
    orphan = add_credential(store)
    job_id = start_cleanup(client)

    def unavailable():
        raise SecretStoreUnavailableError()

    runtime = create_ai_runtime(app.state.database, adapters=provider.adapters(), secret_store_factory=unavailable)
    queue = JobQueue(app.state.database, lease_seconds=settings.job_lease_seconds)
    runner = JobRunner(queue, default_registry(settings), app.state.layout, worker_id="w-unavailable",
                       poll_seconds=0.01, heartbeat_seconds=0.05, recover_seconds=0.1, ai_gateway=runtime.gateway)

    async def main():
        stop = asyncio.Event()
        task = asyncio.create_task(runner.run(stop))
        deadline = time.monotonic() + 15
        try:
            while job_status(app, job_id) not in ("succeeded", "failed"):
                assert time.monotonic() < deadline
                await asyncio.sleep(0.02)
        finally:
            stop.set()
            await asyncio.wait_for(task, 10)

    asyncio.run(main())
    status, result, error = job_row(app, job_id)
    assert status == "failed" and result is None
    assert error == "CredentialCleanupFailed: the OS credential store is unavailable"
    assert orphan in store.references()


# --------------------------------------------------------------------------- races (direct calls)

def _cleanup_job(app, settings):
    queue = JobQueue(app.state.database, lease_seconds=settings.job_lease_seconds)
    return default_registry(settings).enqueue(queue, "ai.credential_cleanup", {"provider_id": "gemini"})


def test_a_credential_activated_after_listing_is_never_deleted(app_client, settings, store):
    """A key change that activates a listed candidate before its delete transaction keeps it."""
    app, client = app_client
    configure(client)
    candidate = add_credential(store)
    original_list = store.list_references

    def list_then_activate():
        listing = original_list()
        connection = sqlite3.connect(app.state.database.path)
        with connection:
            connection.execute("UPDATE ai_providers SET secret_ref = ? WHERE id = 'gemini'",
                               (candidate.opaque_id.hex,))
        connection.close()
        return listing

    store.list_references = list_then_activate
    job = _cleanup_job(app, settings)
    counts = delete_unused_credentials(app.state.database, store, "gemini", job_id=job.id)
    assert candidate in store.references()
    # The previous key (written moments ago by configure()) is kept as recent; the candidate as active.
    assert (counts.deleted, counts.skipped_active, counts.skipped_recent) == (0, 1, 1)


def test_deletion_happens_while_the_database_write_lock_is_held(app_client, settings, store):
    """No key activation can commit between the active-reference check and the delete."""
    app, client = app_client
    configure(client)
    candidate = add_credential(store)
    observed = []

    def try_to_write(reference):
        connection = sqlite3.connect(app.state.database.path, timeout=0)
        try:
            connection.execute("BEGIN IMMEDIATE")
            observed.append("writable")
            connection.rollback()
        except sqlite3.OperationalError as exc:
            observed.append("locked" if "locked" in str(exc) else str(exc))
        finally:
            connection.close()

    store.before_delete = try_to_write
    job = _cleanup_job(app, settings)
    counts = delete_unused_credentials(app.state.database, store, "gemini", job_id=job.id)
    assert counts.deleted == 1 and candidate not in store.references()
    assert observed == ["locked"]


def test_a_cancel_request_stops_cleanup_before_any_deletion(app_client, settings, store):
    app, client = app_client
    configure(client)
    orphans = {add_credential(store), add_credential(store)}
    job = _cleanup_job(app, settings)
    connection = sqlite3.connect(app.state.database.path)
    with connection:
        connection.execute("UPDATE jobs SET cancel_requested = 1 WHERE id = ?", (job.id,))
    connection.close()
    counts = delete_unused_credentials(app.state.database, store, "gemini", job_id=job.id)
    assert counts.cancelled and counts.deleted == 0
    assert orphans <= store.references()


# --------------------------------------------------------------------------- legacy credentials

def test_legacy_credentials_are_reported_as_uncertain_and_never_cleaned(app_client, settings, provider, store):
    from pydantic import SecretStr

    app, client = app_client
    configure(client)
    foreign_legacy = SecretReference.new("gemini")
    store.put_legacy(foreign_legacy, SecretStr(ORPHAN_CANARY), utc_now() - timedelta(days=30))  # old: still kept
    store.put_legacy(SecretReference.new("openrouter"), SecretStr(ORPHAN_CANARY), None)

    body, providers = report(client)
    assert body["legacy_uncertain"] == 2
    assert providers["gemini"]["unused"] == 0 and providers["gemini"]["unused_cleanable"] == 0
    job_id = run_cleanup(app, settings, provider, store, client)
    assert job_row(app, job_id)[1]["deleted"] == 0
    assert foreign_legacy in store.legacy and len(store.legacy) == 2
    assert_no_identifiers(json.dumps(body) + job_logs(app, job_id), store)


def test_a_configured_key_in_the_legacy_format_is_active_and_protected(app_client, settings, provider, store):
    from pydantic import SecretStr

    app, client = app_client
    client.put("/api/v1/ai/providers/gemini", json={"enabled": True})
    legacy = SecretReference.new("gemini")
    store.put_legacy(legacy, SecretStr(KEY), utc_now() - timedelta(days=30))
    connection = sqlite3.connect(app.state.database.path)
    with connection:  # a key configured by a pre-namespace version
        connection.execute("UPDATE ai_providers SET secret_ref = ? WHERE id = 'gemini'", (legacy.opaque_id.hex,))
    connection.close()

    body, providers = report(client)
    assert providers["gemini"]["active"] == "present" and providers["gemini"]["active_legacy"] is True
    assert body["legacy_uncertain"] == 0
    run_cleanup(app, settings, provider, store, client)
    assert legacy in store.legacy

    # An explicit key replacement stores the new key in the namespace and removes the configured legacy one.
    assert client.put("/api/v1/ai/providers/gemini/key", json={"api_key": KEY_2}).status_code == 200
    assert legacy not in store.legacy
    _body, providers = report(client)
    assert providers["gemini"]["active"] == "present" and providers["gemini"]["active_legacy"] is False


# --------------------------------------------------------------------------- two installations, one Windows user

@pytest.fixture
def two_installations(tmp_path, monkeypatch):
    """Two data roots with their own databases and owned namespaces, sharing one (fake) Credential Manager.

    Ownership is resolved through the (in-memory) per-user ownership registry, as in production.
    """
    import importlib

    import app.ai.secrets as secrets_module
    from app.ai.ownership import CredentialOwnership, OwnershipStatus
    from app.ai.secrets import WindowsCredentialManagerSecretStore
    from app.db.engine import Database
    from app.db.schema import ensure_database
    from tests.ai.fakes import FakeWin32Cred

    api = FakeWin32Cred()
    monkeypatch.setattr(secrets_module.sys, "platform", "win32")
    original_import = importlib.import_module
    monkeypatch.setattr(secrets_module.importlib, "import_module",
                        lambda name, *a, **k: api if name == "win32cred" else original_import(name, *a, **k))
    installations = []
    for name in ("a", "b"):
        root = tmp_path / name
        (root / "db").mkdir(parents=True)
        ensure_database(root / "db" / "studio.sqlite")
        database = Database(root / "db" / "studio.sqlite")
        access = CredentialOwnership(database, root, standard_root=tmp_path / "standard").resolve()
        assert access.status is OwnershipStatus.OWNED
        store = WindowsCredentialManagerSecretStore(access.namespace, legacy_access=access.legacy_access)
        installations.append((database, store, access.namespace, root))
    yield api, [item[:3] for item in installations], [item[3] for item in installations]
    for database, *_rest in installations:
        database.dispose()


def _configure_key(database, store, provider_id="gemini", *, age=OLD):
    """Write a credential and make it the configured key of ``provider_id`` in ``database``."""
    from pydantic import SecretStr

    from app.ai.secrets import SecretLifecycle
    from app.db.models import AIProvider

    reference = SecretLifecycle(store).create(provider_id, SecretStr(ORPHAN_CANARY))
    with database.write() as session:
        now = utc_now()
        session.add(AIProvider(id=provider_id, enabled=1, config_json="{}", created_at=now, updated_at=now,
                               secret_ref=reference.opaque_id.hex, key_updated_at=now))
    return reference


def _make_old(api, store, reference, age=OLD):
    target = reference.target_in(store._namespace)
    api.items[target]["LastWritten"] = (utc_now() - age).replace(tzinfo=None)


def _enqueue(database):
    from app.jobs.catalog import AI_CREDENTIAL_CLEANUP
    from app.jobs.runtime import HandlerRegistry

    queue = JobQueue(database, lease_seconds=60)
    return HandlerRegistry([AI_CREDENTIAL_CLEANUP]).enqueue(queue, "ai.credential_cleanup", {"provider_id": "gemini"})


def test_each_installation_gets_a_distinct_stable_namespace(two_installations, tmp_path):
    from app.ai.ownership import CredentialOwnership, read_namespace

    _api, ((db_a, _s, ns_a), (db_b, _t, ns_b)), (root_a, _root_b) = two_installations
    assert ns_a != ns_b
    assert read_namespace(db_a) == ns_a and read_namespace(db_b) == ns_b
    again = CredentialOwnership(db_a, root_a, standard_root=tmp_path / "standard").resolve()
    assert again.namespace == ns_a  # stable across resolutions and restarts


def test_a_malformed_stored_namespace_fails_closed_and_is_never_replaced(two_installations, tmp_path):
    from app.ai.ownership import NAMESPACE_SETTING, CredentialOwnership, OwnershipStatus

    _api, ((database, _s, _ns), _b), (root, _root_b) = two_installations
    connection = sqlite3.connect(database.path)
    with connection:
        connection.execute("UPDATE settings SET value_json = ? WHERE key = ?", ('"not-hex"', NAMESPACE_SETTING))
    connection.close()
    access = CredentialOwnership(database, root, standard_root=tmp_path / "standard").resolve()
    assert access.status is OwnershipStatus.INVALID and access.namespace is None
    assert db_value(database, NAMESPACE_SETTING) == '"not-hex"'


def db_value(database, key):
    connection = sqlite3.connect(database.path)
    try:
        return connection.execute("SELECT value_json FROM settings WHERE key = ?", (key,)).fetchone()[0]
    finally:
        connection.close()


def test_installation_a_cleanup_never_deletes_installation_b_credentials(two_installations):
    api, ((db_a, store_a, _), (db_b, store_b, _)), _roots = two_installations
    active_a = _configure_key(db_a, store_a)
    active_b = _configure_key(db_b, store_b)
    unused_a = SecretReference.new("gemini")
    unused_b = SecretReference.new("gemini")
    from pydantic import SecretStr

    store_a.put(unused_a, SecretStr(ORPHAN_CANARY))
    store_b.put(unused_b, SecretStr(ORPHAN_CANARY))
    for store, reference in ((store_a, active_a), (store_b, active_b), (store_a, unused_a), (store_b, unused_b)):
        _make_old(api, store, reference)

    # A sees only its own credentials: B's active key is not "unused" from A's point of view.
    inventory = credential_inventory(db_a, store_a.list_references(), ["gemini"])
    assert inventory.providers[0].unused == 1 and inventory.providers[0].active == "present"

    counts = delete_unused_credentials(db_a, store_a, "gemini", job_id=_enqueue(db_a).id)
    assert (counts.deleted, counts.skipped_active) == (1, 1)
    assert not store_a.contains(unused_a)
    assert store_a.contains(active_a)                      # A's active key is protected
    assert store_b.contains(active_b) and store_b.contains(unused_b)  # B is untouched

    again = delete_unused_credentials(db_a, store_a, "gemini", job_id=_enqueue(db_a).id)
    assert (again.deleted, again.skipped_active) == (0, 1)  # idempotent
    assert store_b.contains(active_b) and store_b.contains(unused_b)


def test_two_installations_leave_shared_legacy_credentials_untouched(two_installations):
    api, ((db_a, store_a, _), (db_b, store_b, _)), _roots = two_installations
    _configure_key(db_a, store_a)
    legacy = SecretReference.new("gemini")
    api.items[legacy.legacy_target_name] = {"TargetName": legacy.legacy_target_name, "Type": 1,
                                            "CredentialBlob": b"x\x00", "LastWritten": None}
    for database, store in ((db_a, store_a), (db_b, store_b)):
        inventory = credential_inventory(database, store.list_references(), ["gemini"])
        assert inventory.legacy_uncertain == 1 and inventory.providers[0].unused_cleanable == 0
        delete_unused_credentials(database, store, "gemini", job_id=_enqueue(database).id)
    assert legacy.legacy_target_name in api.items


def test_cancellation_still_prevents_deletions_with_namespaces(two_installations):
    api, ((db_a, store_a, _), _b), _roots = two_installations
    _configure_key(db_a, store_a)
    from pydantic import SecretStr

    orphans = [SecretReference.new("gemini"), SecretReference.new("gemini")]
    for reference in orphans:
        store_a.put(reference, SecretStr(ORPHAN_CANARY))
        _make_old(api, store_a, reference)
    job = _enqueue(db_a)
    connection = sqlite3.connect(db_a.path)
    with connection:
        connection.execute("UPDATE jobs SET cancel_requested = 1 WHERE id = ?", (job.id,))
    connection.close()
    counts = delete_unused_credentials(db_a, store_a, "gemini", job_id=job.id)
    assert counts.cancelled and counts.deleted == 0
    assert all(store_a.contains(reference) for reference in orphans)


def test_the_production_runtime_uses_this_installations_owned_namespace(two_installations, tmp_path):
    from app.ai.secrets import WindowsCredentialManagerSecretStore

    _api, ((database, _s, namespace), _b), (root, _root_b) = two_installations
    runtime = create_ai_runtime(database, adapters={}, data_root=root, standard_root=tmp_path / "standard")
    store = runtime.gateway.secret_store()
    assert isinstance(store, WindowsCredentialManagerSecretStore)
    assert store._namespace == namespace
