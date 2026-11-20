from __future__ import annotations

import importlib

import pytest
from pydantic import SecretStr, ValidationError

import app.ai.secrets as secrets
from app.ai.secrets import (
    APPLICATION_ID,
    CRED_MAX_CREDENTIAL_BLOB_SIZE,
    SecretCleanupPendingError,
    SecretLifecycle,
    SecretNotFoundError,
    SecretReference,
    SecretReplacementError,
    SecretSizeError,
    SecretStore,
    SecretStoreOperationError,
    SecretStoreUnavailableError,
    WindowsCredentialManagerSecretStore,
    _encode_secret,
    create_secret_store,
)
from tests.ai.fakes import InMemorySecretStore

CANARY_OLD = "sk-or-v1-old-secret-canary-8f1c"
CANARY_NEW = "AIza-new-secret-canary-9d2a"


def assert_secret_matches(actual: str, expected: str) -> None:
    if actual != expected:
        raise AssertionError("retrieved secret did not match the canary")


def assert_secret_absent(secret: str, rendered: str) -> None:
    if secret in rendered:
        raise AssertionError("secret canary appeared in safe output")


class SimulatedWindowsError(OSError):
    def __init__(self, code: int, detail: str) -> None:
        super().__init__(code, detail)
        self.winerror = code


class FakeWin32Cred:
    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_LOCAL_MACHINE = 2

    def __init__(self) -> None:
        self.items: dict[str, dict[str, object]] = {}
        self.fail_next: set[str] = set()
        self.last_write: dict[str, object] | None = None

    def __repr__(self) -> str:
        return f"FakeWin32Cred(entries={len(self.items)})"

    def _fail(self, operation: str) -> None:
        if operation in self.fail_next:
            self.fail_next.remove(operation)
            raise SimulatedWindowsError(5, "backend failure with " + CANARY_NEW)

    def CredWrite(self, credential: dict[str, object], flags: int) -> None:
        self._fail("write")
        assert flags == 0
        target = str(credential["TargetName"])
        credential = dict(credential)
        if isinstance(credential.get("CredentialBlob"), str):
            credential["CredentialBlob"] = credential["CredentialBlob"].encode("utf-16-le")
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
        self.last_filter = filter_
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


def _windows_store(monkeypatch, api: FakeWin32Cred | None = None) -> tuple[WindowsCredentialManagerSecretStore, FakeWin32Cred]:
    api = api or FakeWin32Cred()
    monkeypatch.setattr(secrets.sys, "platform", "win32")
    original_import = importlib.import_module

    def fake_import(name: str, *args, **kwargs):
        if name == "win32cred":
            return api
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(secrets.importlib, "import_module", fake_import)
    return WindowsCredentialManagerSecretStore(), api


def test_test_fake_implements_the_same_protocol_and_basic_operations():
    store = InMemorySecretStore()
    assert isinstance(store, SecretStore)
    reference = SecretReference.new("gemini")
    assert not store.contains(reference)
    store.put(reference, SecretStr(CANARY_OLD))
    assert store.contains(reference)
    assert_secret_matches(store.get(reference).get_secret_value(), CANARY_OLD)
    store.put(reference, SecretStr(CANARY_NEW))
    assert_secret_matches(store.get(reference).get_secret_value(), CANARY_NEW)
    store.delete(reference)
    store.delete(reference)  # idempotent
    assert not store.contains(reference)
    with pytest.raises(SecretNotFoundError):
        store.get(reference)
    assert_secret_absent(CANARY_OLD, repr(store))
    assert_secret_absent(CANARY_NEW, repr(store))


def test_lifecycle_create_get_contains_and_delete():
    store = InMemorySecretStore()
    lifecycle = SecretLifecycle(store)
    reference = lifecycle.create("gemini", SecretStr(CANARY_OLD))
    assert reference.provider_id == "gemini"
    assert lifecycle.contains(reference)
    assert_secret_matches(lifecycle.get(reference).get_secret_value(), CANARY_OLD)
    lifecycle.delete(reference)
    assert not lifecycle.contains(reference)


def test_create_retries_a_collision_without_overwriting_existing_secret(monkeypatch):
    store = InMemorySecretStore()
    lifecycle = SecretLifecycle(store)
    existing = SecretReference.new("gemini")
    replacement = SecretReference.new("gemini")
    store.put(existing, SecretStr(CANARY_OLD))
    candidates = iter((existing, replacement))
    monkeypatch.setattr(SecretReference, "new", classmethod(lambda _cls, _provider: next(candidates)))

    created = lifecycle.create("gemini", SecretStr(CANARY_NEW))

    assert created == replacement
    assert_secret_matches(lifecycle.get(existing).get_secret_value(), CANARY_OLD)
    assert_secret_matches(lifecycle.get(replacement).get_secret_value(), CANARY_NEW)


def test_reference_and_target_are_stable_and_do_not_contain_user_material():
    reference = SecretReference.new("openrouter")
    target = reference.target_name
    assert target == f"{APPLICATION_ID}:ai:v1:openrouter:{reference.opaque_id.hex}"
    assert_secret_absent(CANARY_OLD, target)
    assert "@" not in target
    assert "opaque_id" in reference.model_dump_json()
    with pytest.raises(ValidationError):
        SecretReference(provider_id="../private", opaque_id=reference.opaque_id)
    with pytest.raises(ValidationError):
        SecretReference(provider_id="gemini", opaque_id="not-a-uuid")


@pytest.mark.parametrize("secret", ["a" * (CRED_MAX_CREDENTIAL_BLOB_SIZE + 1), "\x00bad"])
def test_credential_blob_rejects_over_limit_and_nul(secret):
    with pytest.raises(SecretSizeError) as raised:
        _encode_secret(SecretStr(secret))
    assert secret not in str(raised.value)


def test_credential_blob_uses_utf16le_byte_boundaries():
    exact = SecretStr("é" * (CRED_MAX_CREDENTIAL_BLOB_SIZE // 2))
    assert len(_encode_secret(exact).encode("utf-16-le")) == CRED_MAX_CREDENTIAL_BLOB_SIZE
    with pytest.raises(SecretSizeError):
        _encode_secret(SecretStr("é" * (CRED_MAX_CREDENTIAL_BLOB_SIZE // 2 + 1)))
    with pytest.raises(SecretSizeError):
        _encode_secret(SecretStr(""))


def test_credential_blob_requires_secretstr_and_safe_utf16le():
    with pytest.raises(SecretSizeError):
        _encode_secret(CANARY_OLD)  # type: ignore[arg-type]
    with pytest.raises(SecretSizeError):
        _encode_secret(SecretStr("\ud800"))


def test_unsupported_platform_fails_closed_without_fallback(monkeypatch, tmp_path):
    monkeypatch.setattr(secrets.sys, "platform", "linux")
    with pytest.raises(SecretStoreUnavailableError) as raised:
        create_secret_store()
    assert "Windows Credential Manager" in str(raised.value)
    assert list(tmp_path.iterdir()) == []


def test_missing_pywin32_backend_fails_closed(monkeypatch):
    monkeypatch.setattr(secrets.sys, "platform", "win32")

    def unavailable(name: str):
        if name == "win32cred":
            raise ImportError("missing module " + CANARY_NEW)
        raise AssertionError("unexpected import")

    monkeypatch.setattr(secrets.importlib, "import_module", unavailable)
    with pytest.raises(SecretStoreUnavailableError) as raised:
        create_secret_store()
    assert_secret_absent(CANARY_NEW, str(raised.value))


def test_factory_selects_explicit_windows_backend_not_test_fake(monkeypatch):
    api = FakeWin32Cred()
    monkeypatch.setattr(secrets.sys, "platform", "win32")
    monkeypatch.setattr(secrets.importlib, "import_module", lambda name: api if name == "win32cred" else None)
    store = create_secret_store()
    assert type(store) is WindowsCredentialManagerSecretStore


def test_credential_manager_payload_uses_generic_type_and_explicit_persistence(monkeypatch):
    store, api = _windows_store(monkeypatch)
    reference = SecretReference.new("gemini")
    store.put(reference, SecretStr(CANARY_OLD))
    assert api.last_write is not None
    assert api.last_write["TargetName"] == reference.target_name
    assert api.last_write["Type"] == api.CRED_TYPE_GENERIC
    assert api.last_write["Persist"] == api.CRED_PERSIST_LOCAL_MACHINE
    written_blob = api.last_write["CredentialBlob"]
    if not isinstance(written_blob, bytes) or written_blob != CANARY_OLD.encode("utf-16-le"):
        raise AssertionError("credential blob did not use the documented UTF-16LE encoding")
    assert api.last_write["UserName"] == "GTA6MediaStudio"
    assert api.last_write["Comment"] == "GTA VI Media Studio provider credential"


def test_windows_backend_round_trip_replace_missing_and_idempotent_delete(monkeypatch):
    store, api = _windows_store(monkeypatch)
    reference = SecretReference.new("gemini")
    assert not store.contains(reference)
    with pytest.raises(SecretNotFoundError):
        store.get(reference)
    store.put(reference, SecretStr(CANARY_OLD))
    assert store.contains(reference)
    assert_secret_matches(store.get(reference).get_secret_value(), CANARY_OLD)
    store.put(reference, SecretStr(CANARY_NEW))
    assert_secret_matches(store.get(reference).get_secret_value(), CANARY_NEW)
    store.delete(reference)
    store.delete(reference)
    assert not store.contains(reference)
    assert not api.items


@pytest.mark.parametrize("operation", ["write", "read", "delete"])
def test_backend_exception_is_sanitized_and_never_falls_back(monkeypatch, tmp_path, operation):
    store, api = _windows_store(monkeypatch)
    reference = SecretReference.new("gemini")
    if operation != "write":
        store.put(reference, SecretStr(CANARY_OLD))
    api.fail_next.add(operation)

    with pytest.raises(SecretStoreOperationError) as raised:
        if operation == "write":
            store.put(reference, SecretStr(CANARY_NEW))
        elif operation == "read":
            store.get(reference)
        else:
            store.delete(reference)

    assert_secret_absent(CANARY_NEW, str(raised.value))
    assert_secret_absent(CANARY_OLD, str(raised.value))
    assert list(tmp_path.iterdir()) == []
    if operation == "delete":
        assert_secret_matches(store.get(reference).get_secret_value(), CANARY_OLD)


def test_missing_reference_is_distinct_from_backend_failure(monkeypatch):
    store, api = _windows_store(monkeypatch)
    reference = SecretReference.new("gemini")
    assert not store.contains(reference)
    api.fail_next.add("read")
    with pytest.raises(SecretStoreOperationError):
        store.contains(reference)


def test_failed_new_write_preserves_previous_secret(monkeypatch):
    store = InMemorySecretStore()
    lifecycle = SecretLifecycle(store)
    old_reference = lifecycle.create("gemini", SecretStr(CANARY_OLD))
    store.fail_next("put")

    with pytest.raises(SecretStoreOperationError) as raised:
        lifecycle.replace(old_reference, SecretStr(CANARY_NEW), activate_reference=lambda _ref: True)

    assert_secret_absent(CANARY_NEW, str(raised.value))
    assert_secret_matches(lifecycle.get(old_reference).get_secret_value(), CANARY_OLD)


def test_failed_activation_cleans_new_credential_and_preserves_old():
    store = InMemorySecretStore()
    lifecycle = SecretLifecycle(store)
    old_reference = lifecycle.create("gemini", SecretStr(CANARY_OLD))

    with pytest.raises(SecretReplacementError):
        lifecycle.replace(old_reference, SecretStr(CANARY_NEW), activate_reference=lambda _ref: False)

    assert store.contains(old_reference)
    assert_secret_matches(lifecycle.get(old_reference).get_secret_value(), CANARY_OLD)
    assert len(store._items) == 1


def test_cleanup_failure_after_declined_activation_is_explicit_and_non_destructive():
    store = InMemorySecretStore()
    lifecycle = SecretLifecycle(store)
    old_reference = lifecycle.create("gemini", SecretStr(CANARY_OLD))
    store.fail_next("delete")

    with pytest.raises(SecretCleanupPendingError) as raised:
        lifecycle.replace(old_reference, SecretStr(CANARY_NEW), activate_reference=lambda _ref: False)

    assert "cleanup" in str(raised.value)
    assert raised.value.active_reference == old_reference
    assert raised.value.stale_reference is None
    assert raised.value.orphan_reference is not None
    assert store.contains(old_reference) and store.contains(raised.value.orphan_reference)
    assert_secret_absent(CANARY_OLD, repr(raised.value))
    assert_secret_absent(CANARY_NEW, repr(raised.value))


def test_old_credential_cleanup_failure_reports_new_active_and_old_stale():
    store = InMemorySecretStore()
    lifecycle = SecretLifecycle(store)
    old_reference = lifecycle.create("gemini", SecretStr(CANARY_OLD))
    store.fail_next("delete")

    with pytest.raises(SecretCleanupPendingError) as raised:
        lifecycle.replace(old_reference, SecretStr(CANARY_NEW), activate_reference=lambda _ref: True)

    new_reference = raised.value.active_reference
    assert new_reference is not None and new_reference != old_reference
    assert raised.value.stale_reference == old_reference
    assert store.contains(old_reference) and store.contains(new_reference)
    assert_secret_matches(lifecycle.get(new_reference).get_secret_value(), CANARY_NEW)


def test_uncertain_activation_preserves_both_and_does_not_leak_callback_error():
    store = InMemorySecretStore()
    lifecycle = SecretLifecycle(store)
    old_reference = lifecycle.create("gemini", SecretStr(CANARY_OLD))

    def uncertain(_reference):
        raise RuntimeError("commit may have succeeded " + CANARY_NEW)

    with pytest.raises(SecretCleanupPendingError) as raised:
        lifecycle.replace(old_reference, SecretStr(CANARY_NEW), activate_reference=uncertain)

    new_reference = raised.value.orphan_reference
    assert new_reference is not None
    assert raised.value.previous_reference == old_reference
    assert raised.value.active_reference is None and raised.value.stale_reference is None
    assert store.contains(old_reference) and store.contains(new_reference)
    assert_secret_absent(CANARY_NEW, str(raised.value))


def test_successful_replacement_activates_new_then_removes_old():
    store = InMemorySecretStore()
    lifecycle = SecretLifecycle(store)
    old_reference = lifecycle.create("gemini", SecretStr(CANARY_OLD))
    active: list[SecretReference] = [old_reference]

    def activate(new_reference: SecretReference) -> bool:
        active[0] = new_reference
        return True

    new_reference = lifecycle.replace(old_reference, SecretStr(CANARY_NEW), activate_reference=activate)
    assert active == [new_reference]
    assert not store.contains(old_reference)
    assert_secret_matches(lifecycle.get(new_reference).get_secret_value(), CANARY_NEW)


# --------------------------------------------------------------------------- list_references (Batch 8.4)

def test_in_memory_fake_lists_references_without_values():
    store = InMemorySecretStore()
    reference = SecretReference.new("gemini")
    store.put(reference, SecretStr(CANARY_NEW))
    listing = store.list_references()
    assert [item.reference for item in listing.references] == [reference]
    assert_secret_absent(CANARY_NEW, repr(listing))


@pytest.mark.parametrize("target", [
    None, 42, "", "GTA6MediaStudio:ai:v1", "GTA6MediaStudio:ai:v1:gemini",
    "GTA6MediaStudio:ai:v1:gemini:" + "0" * 31,
    "GTA6MediaStudio:ai:v1:gemini:" + "z" * 32,
    "GTA6MediaStudio:ai:v1:gemini:" + "A" * 32,                      # not the canonical lowercase hex
    "GTA6MediaStudio:ai:v1:gemini:" + "a" * 32 + ":extra",
    "GTA6MediaStudio:ai:v1:Gemini:" + "a" * 32,                      # invalid provider id
    "gta6mediastudio:ai:v1:gemini:" + "a" * 32,                      # wrong case prefix
    "GTA6MediaStudio:ai:v2:gemini:" + "a" * 32,
    "OtherApp:ai:v1:gemini:" + "a" * 32,
])
def test_parse_target_accepts_only_the_exact_format(target):
    assert secrets.parse_target(target) is None


def test_parse_target_round_trips_a_reference():
    reference = SecretReference.new("openrouter")
    assert secrets.parse_target(reference.target_name) == reference


def test_windows_list_references_parses_targets_and_discards_values(monkeypatch):
    from datetime import UTC, datetime, timedelta, timezone

    store, api = _windows_store(monkeypatch)
    naive, aware = SecretReference.new("gemini"), SecretReference.new("openrouter")
    unknown_time = SecretReference.new("gemini")
    store.put(naive, SecretStr(CANARY_OLD))
    store.put(aware, SecretStr(CANARY_NEW))
    store.put(unknown_time, SecretStr(CANARY_NEW))
    api.items[naive.target_name]["LastWritten"] = datetime(2026, 11, 1, 12, 0, 0)  # FILETIME is UTC
    api.items[aware.target_name]["LastWritten"] = datetime(2026, 11, 1, 16, 0, 0,
                                                           tzinfo=timezone(timedelta(hours=4)))
    # A target under the prefix in the wrong format, and a non-generic credential with a valid name.
    api.items["GTA6MediaStudio:ai:v1:gemini:not-a-uuid"] = {"TargetName": "GTA6MediaStudio:ai:v1:gemini:not-a-uuid",
                                                            "Type": 1, "CredentialBlob": b"x\x00"}
    other = SecretReference.new("gemini")
    api.items[other.target_name] = {"TargetName": other.target_name, "Type": 2, "CredentialBlob": b"x\x00"}
    api.items["Unrelated:target"] = {"TargetName": "Unrelated:target", "Type": 1}

    listing = store.list_references()
    assert api.last_filter == "GTA6MediaStudio:ai:v1:*"
    found = {item.reference: item.last_written_at for item in listing.references}
    assert set(found) == {naive, aware, unknown_time}
    assert found[naive] == datetime(2026, 11, 1, 12, 0, 0, tzinfo=UTC)
    assert found[aware] == datetime(2026, 11, 1, 12, 0, 0, tzinfo=UTC)
    assert found[unknown_time] is None
    assert listing.unrecognized == 2
    for secret in (CANARY_OLD, CANARY_NEW):
        assert_secret_absent(secret, repr(listing))


def test_windows_list_references_with_no_match_is_empty(monkeypatch):
    store, _api = _windows_store(monkeypatch)
    listing = store.list_references()
    assert listing.references == () and listing.unrecognized == 0


def test_windows_list_references_failure_is_sanitized(monkeypatch):
    store, api = _windows_store(monkeypatch)
    api.fail_next.add("enumerate")
    with pytest.raises(SecretStoreOperationError) as caught:
        store.list_references()
    assert_secret_absent(CANARY_NEW, str(caught.value) + repr(caught.value))
    assert caught.value.__cause__ is None and caught.value.__suppress_context__
