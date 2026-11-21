"""P1: the ownership lock is one per-user mutex in the *global* namespace (all logon sessions).

Unit tests drive :class:`GlobalUserMutex` with fake pywin32 modules; the in-memory race tests
prove that the complete read → validate → write → verify sequence is serialized. Real-mutex and
multi-process tests are in ``test_windows_ownership_integration.py`` (opt-in).
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from app.ai.ownership import (
    MUTEX_PREFIX,
    CredentialOwnership,
    GlobalUserMutex,
    OwnershipActionError,
    OwnershipRegistryError,
    OwnershipStatus,
    mutex_sddl,
    user_mutex_name,
)
from app.db.engine import Database
from app.db.schema import ensure_database
from tests.ai.fakes import InMemoryOwnershipRegistry

SID = "S-1-5-21-1111111111-2222222222-3333333333-1001"
OTHER_SID = "S-1-5-21-1111111111-2222222222-3333333333-1002"


class FakeEvent:
    WAIT_OBJECT_0, WAIT_ABANDONED, WAIT_TIMEOUT, WAIT_FAILED = 0, 0x80, 0x102, 0xFFFFFFFF

    def __init__(self, result=0, create_error: Exception | None = None, wait_error: Exception | None = None):
        self.result, self.create_error, self.wait_error = result, create_error, wait_error
        self.calls: list[tuple] = []

    def CreateMutex(self, attributes, initial_owner, name):
        self.calls.append(("create", attributes.SECURITY_DESCRIPTOR, initial_owner, name))
        if self.create_error is not None:
            raise self.create_error
        return "handle"

    def WaitForSingleObject(self, handle, timeout):
        self.calls.append(("wait", handle, timeout))
        if self.wait_error is not None:
            raise self.wait_error
        return self.result

    def ReleaseMutex(self, handle):
        self.calls.append(("release", handle))


class FakeApi:
    def __init__(self, event: FakeEvent):
        self.event = event

    def CloseHandle(self, handle):
        self.event.calls.append(("close", handle))


SYSTEM = "S-1-5-18"
#: The descriptor a real mutex created by this application reads back (see ownership.py constants).
GOOD_CONTROL = 0x9004
MUTEX_ALL_ACCESS = 0x001F0001


def good_aces(sid: str = SID):
    return [((0, 0), MUTEX_ALL_ACCESS, sid), ((0, 0), MUTEX_ALL_ACCESS, SYSTEM)]


class FakeAcl:
    def __init__(self, aces):
        self.aces = aces

    def GetAceCount(self):
        return len(self.aces)

    def GetAce(self, index):
        return self.aces[index]


class FakeSecurity:
    """Fake ``win32security``: the read-back descriptor (owner, control flags, DACL) is configurable."""

    SDDL_REVISION_1, SE_KERNEL_OBJECT, OWNER_SECURITY_INFORMATION, DACL_SECURITY_INFORMATION = 1, 6, 1, 4

    class SECURITY_ATTRIBUTES:
        SECURITY_DESCRIPTOR = None
        bInheritHandle = True

    def __init__(self, owner: str = SID, *, control: int = GOOD_CONTROL, aces=None, dacl_is_null: bool = False,
                 fail: str | None = None):
        self.owner, self.control, self.dacl_is_null, self.fail = owner, control, dacl_is_null, fail
        self.aces = good_aces() if aces is None else aces
        self.requested: list[int] = []

    def ConvertStringSecurityDescriptorToSecurityDescriptor(self, sddl, revision):
        assert revision == 1
        return sddl

    def GetSecurityInfo(self, handle, object_type, information):
        assert object_type == 6 and information & 1
        self.requested.append(information)
        if self.fail == "GetSecurityInfo":
            raise OSError(5, "Access is denied")
        fake = self

        class Descriptor:
            def GetSecurityDescriptorOwner(self):
                return fake.owner

            def GetSecurityDescriptorControl(self):
                if fake.fail == "control":
                    raise OSError(87, "The parameter is incorrect")
                return fake.control, 1

            def GetSecurityDescriptorDacl(self):
                return None if fake.dacl_is_null else FakeAcl(fake.aces)

        return Descriptor()

    def ConvertSidToStringSid(self, sid):
        if self.fail == "sid":
            raise OSError(1337, "The security ID structure is invalid")
        return sid


def make_mutex(event: FakeEvent, owner: str = SID, sid: str = SID) -> GlobalUserMutex:
    return GlobalUserMutex(user_mutex_name(sid), sid, win32event=event, win32api=FakeApi(event),
                           win32security=FakeSecurity(owner), timeout_ms=1234)


def kinds(event: FakeEvent) -> list[str]:
    return [call[0] for call in event.calls]


# --------------------------------------------------------------------------- naming and DACL

def test_the_lock_is_a_global_per_user_mutex_without_the_raw_sid():
    name = user_mutex_name(SID)
    assert name.startswith("Global\\") and name.startswith(MUTEX_PREFIX)
    assert not name.startswith("Local\\") and "Local\\" not in name
    assert SID not in name and "S-1-" not in name
    assert user_mutex_name(SID) == name                      # same user, any session: same mutex
    assert user_mutex_name(OTHER_SID) != name                 # different users: separate mutexes
    assert name.count("\\") == 1                              # a valid kernel object name


@pytest.mark.parametrize("sid", [None, "", "not-a-sid", 42])
def test_an_unusable_user_identity_fails_closed(sid):
    with pytest.raises(OwnershipRegistryError):
        user_mutex_name(sid)


def test_the_mutex_is_created_with_a_restrictive_protected_dacl():
    event = FakeEvent()
    with make_mutex(event).held():
        pass
    _kind, descriptor, initial_owner, name = event.calls[0]
    assert descriptor == mutex_sddl(SID) == f"O:{SID}D:P(A;;GA;;;{SID})(A;;GA;;;SY)"
    assert initial_owner is False and name == user_mutex_name(SID)
    assert "WD" not in descriptor and "AU" not in descriptor and "BU" not in descriptor  # no broad groups


# --------------------------------------------------------------------------- acquisition outcomes

def test_a_normal_acquisition_waits_with_a_timeout_releases_and_closes():
    event = FakeEvent()
    with make_mutex(event).held():
        assert kinds(event) == ["create", "wait"]
    assert kinds(event) == ["create", "wait", "release", "close"]
    assert event.calls[1][2] == 1234


def test_an_abandoned_mutex_is_acquired_and_released():
    event = FakeEvent(result=FakeEvent.WAIT_ABANDONED)
    entered = []
    with make_mutex(event).held():
        entered.append(True)
    assert entered and kinds(event) == ["create", "wait", "release", "close"]


@pytest.mark.parametrize("result", [FakeEvent.WAIT_TIMEOUT, FakeEvent.WAIT_FAILED])
def test_a_timeout_or_failed_wait_never_proceeds(result):
    event = FakeEvent(result=result)
    with pytest.raises(OwnershipRegistryError):
        with make_mutex(event).held():
            pytest.fail("the protected section must not run")
    assert kinds(event) == ["create", "wait", "close"]       # not owned: nothing to release


def test_access_denied_on_creation_fails_closed():
    denied = OSError(5, "Access is denied")
    event = FakeEvent(create_error=denied)
    with pytest.raises(OwnershipRegistryError):
        with make_mutex(event).held():
            pytest.fail("the protected section must not run")
    assert kinds(event) == ["create"]


def test_a_wait_error_fails_closed_and_closes_the_handle():
    event = FakeEvent(wait_error=OSError(6, "The handle is invalid"))
    with pytest.raises(OwnershipRegistryError):
        with make_mutex(event).held():
            pytest.fail("the protected section must not run")
    assert kinds(event) == ["create", "wait", "close"]


def test_a_mutex_squatted_by_another_account_is_never_trusted():
    event = FakeEvent()
    with pytest.raises(OwnershipRegistryError):
        with make_mutex(event, owner=OTHER_SID).held():
            pytest.fail("the protected section must not run")
    assert kinds(event) == ["create", "close"]               # never waited on, never released


def test_the_mutex_is_released_when_the_protected_section_raises():
    event = FakeEvent()
    with pytest.raises(RuntimeError):
        with make_mutex(event).held():
            raise RuntimeError("failure while holding the lock")
    assert kinds(event) == ["create", "wait", "release", "close"]


# --------------------------------------------------------------------------- the whole transaction is serialized

class SlowRegistry(InMemoryOwnershipRegistry):
    """Widens the window between reading a record and writing a claim."""

    def __init__(self, *, lock_enabled: bool = True) -> None:
        super().__init__()
        self.lock_enabled = lock_enabled

    def lock(self):
        if self.lock_enabled:
            return super().lock()
        from contextlib import nullcontext

        return nullcontext()

    def read(self, name):
        value = super().read(name)
        time.sleep(0.05)
        return value


def _unconfirmed_copies(tmp_path: Path, namespace: str, count: int):
    import json

    from app.db.models import Setting, utc_now

    installations = []
    for index in range(count):
        root = tmp_path / f"copy{index}"
        (root / "db").mkdir(parents=True)
        ensure_database(root / "db" / "studio.sqlite")
        database = Database(root / "db" / "studio.sqlite")
        with database.write() as session:
            session.add(Setting(key="ai.credential_namespace", value_json=json.dumps(namespace), updated_at=utc_now()))
        installations.append((root, database))
    return installations


def _race(tmp_path: Path, registry, count: int = 4):
    namespace = "1234567890abcdef1234567890abcdef"
    copies = _unconfirmed_copies(tmp_path, namespace, count)
    barrier = threading.Barrier(count)
    outcomes = []

    def confirm(root, database):
        ownership = CredentialOwnership(database, root, lambda: registry, standard_root=tmp_path / "standard")
        barrier.wait()
        try:
            outcomes.append(("owned", ownership.confirm_original().status))
        except OwnershipActionError:
            outcomes.append(("refused", None))

    threads = [threading.Thread(target=confirm, args=copy) for copy in copies]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    finals = [CredentialOwnership(db, root, lambda: registry, standard_root=tmp_path / "standard").resolve()
              for root, db in copies]
    for _root, database in copies:
        database.dispose()
    return outcomes, finals


def test_independent_data_directories_racing_for_one_namespace_have_exactly_one_owner(tmp_path):
    outcomes, finals = _race(tmp_path, SlowRegistry())
    assert sorted(kind for kind, _ in outcomes) == ["owned", "refused", "refused", "refused"]
    assert [access.status for access in finals].count(OwnershipStatus.OWNED) == 1
    assert [access.status for access in finals].count(OwnershipStatus.FOREIGN) == 3


def test_without_the_lock_the_same_race_produces_more_than_one_claim(tmp_path):
    """Negative control: proves the race test is sensitive to the lock."""
    outcomes, _finals = _race(tmp_path, SlowRegistry(lock_enabled=False))
    assert [kind for kind, _ in outcomes].count("owned") > 1


def test_a_lost_race_leaves_the_loser_without_any_credential_access(tmp_path, monkeypatch):
    import importlib

    import app.ai.secrets as secrets_module
    from app.ai.ownership import CredentialOwnershipError
    from app.ai.secrets import SecretNotFoundError, SecretReference, WindowsCredentialManagerSecretStore
    from app.ai.service import create_ai_runtime
    from tests.ai.fakes import FakeWin32Cred

    api = FakeWin32Cred()
    monkeypatch.setattr(secrets_module.sys, "platform", "win32")
    original_import = importlib.import_module
    monkeypatch.setattr(secrets_module.importlib, "import_module",
                        lambda name, *a, **k: api if name == "win32cred" else original_import(name, *a, **k))
    registry = SlowRegistry()
    namespace = "1234567890abcdef1234567890abcdef"
    (root_a, db_a), (root_b, db_b) = _unconfirmed_copies(tmp_path, namespace, 2)

    def runtime(root, database):
        return create_ai_runtime(database, adapters={}, data_root=root, standard_root=tmp_path / "standard",
                                 ownership_registry_factory=lambda: registry,
                                 secret_store_builder=lambda ns, *, legacy_access: WindowsCredentialManagerSecretStore(
                                     ns, legacy_access=legacy_access))

    winner, loser = runtime(root_a, db_a), runtime(root_b, db_b)
    results = {}
    barrier = threading.Barrier(2)

    def confirm(label, rt):
        barrier.wait()
        try:
            results[label] = rt.ownership.confirm_original().status
        except OwnershipActionError:
            results[label] = "refused"

    threads = [threading.Thread(target=confirm, args=item) for item in (("a", winner), ("b", loser))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    if results["a"] == "refused":
        winner, loser = loser, winner
    assert sorted(map(str, results.values())) == ["owned", "refused"]

    from pydantic import SecretStr

    reference = SecretReference.new("gemini")
    winner.gateway.secret_store().put(reference, SecretStr("test-only-winner-key-7f01"))
    with pytest.raises(CredentialOwnershipError):
        loser.gateway.secret_store()          # cannot read, overwrite or delete anything
    assert winner.gateway.secret_store().get(reference).get_secret_value() == "test-only-winner-key-7f01"
    with pytest.raises(SecretNotFoundError):
        WindowsCredentialManagerSecretStore("fedcba9876543210fedcba9876543210").get(reference)
    db_a.dispose()
    db_b.dispose()


def test_a_lock_failure_blocks_every_ownership_mutation(tmp_path):
    registry = InMemoryOwnershipRegistry()
    (root, database), = _unconfirmed_copies(tmp_path, "1234567890abcdef1234567890abcdef", 1)
    ownership = CredentialOwnership(database, root, lambda: registry, standard_root=tmp_path / "standard")
    for action in ("confirm_original", "register_independent", "transfer"):
        registry.fail_next.add("lock")
        with pytest.raises(OwnershipActionError):
            getattr(ownership, action)()
    registry.fail_next.add("lock")
    assert ownership.resolve().status is OwnershipStatus.INVALID
    assert registry.values == {}  # nothing was written by any path
    database.dispose()


def test_a_claim_that_does_not_read_back_fails_closed(tmp_path):
    class LossyRegistry(InMemoryOwnershipRegistry):
        def write(self, name, value):
            super().write(name, value.replace("copy0", "elsewhere"))

    registry = LossyRegistry()
    (root, database), = _unconfirmed_copies(tmp_path, "1234567890abcdef1234567890abcdef", 1)
    ownership = CredentialOwnership(database, root, lambda: registry, standard_root=tmp_path / "standard")
    with pytest.raises(OwnershipActionError):
        ownership.confirm_original()
    assert ownership.resolve().status is not OwnershipStatus.OWNED
    database.dispose()


# --------------------------------------------------------------------------- DACL read-back (P2)

def mutex_with(security: FakeSecurity, event: FakeEvent | None = None) -> tuple[GlobalUserMutex, FakeEvent]:
    event = event or FakeEvent()
    return GlobalUserMutex(user_mutex_name(SID, ".test-" + "c" * 32), SID, win32event=event,
                           win32api=FakeApi(event), win32security=security, timeout_ms=1234), event


def test_the_expected_descriptor_is_accepted_and_both_owner_and_dacl_are_read_back():
    security = FakeSecurity()
    mutex, event = mutex_with(security)
    assert mutex.descriptor_problem("handle") is None
    with mutex.held():
        pass
    assert kinds(event) == ["create", "wait", "release", "close"]
    assert security.requested and all(info == 1 | 4 for info in security.requested)  # owner and DACL


def test_the_trustee_order_does_not_matter():
    mutex, _event = mutex_with(FakeSecurity(aces=list(reversed(good_aces()))))
    assert mutex.descriptor_problem("handle") is None


@pytest.mark.parametrize("security, reason", [
    # A pre-existing mutex with a broader DACL: an extra Everyone / Authenticated Users / Users ACE.
    (FakeSecurity(aces=good_aces() + [((0, 0), MUTEX_ALL_ACCESS, "S-1-1-0")]), "unexpected number of ACEs"),
    # Same count, but another account instead of SYSTEM.
    (FakeSecurity(aces=[((0, 0), MUTEX_ALL_ACCESS, SID), ((0, 0), MUTEX_ALL_ACCESS, "S-1-5-11")]),
     "unexpected trustee"),
    (FakeSecurity(aces=[((0, 0), MUTEX_ALL_ACCESS, SID), ((0, 0), MUTEX_ALL_ACCESS, SID)]), "unexpected trustee"),
    # Broader or narrower access masks.
    (FakeSecurity(aces=[((0, 0), 0x10000000, SID), ((0, 0), MUTEX_ALL_ACCESS, SYSTEM)]), "unexpected access mask"),
    (FakeSecurity(aces=[((0, 0), 0x00100000, SID), ((0, 0), MUTEX_ALL_ACCESS, SYSTEM)]), "unexpected access mask"),
    # A deny ACE (type 1) or another ACE type.
    (FakeSecurity(aces=[((1, 0), MUTEX_ALL_ACCESS, SID), ((0, 0), MUTEX_ALL_ACCESS, SYSTEM)]), "unexpected ACE type"),
    # Inherited (0x10) or inheritable (0x02) ACEs.
    (FakeSecurity(aces=[((0, 0x10), MUTEX_ALL_ACCESS, SID), ((0, 0), MUTEX_ALL_ACCESS, SYSTEM)]),
     "inherited or inheritable ACE"),
    (FakeSecurity(aces=[((0, 0x02), MUTEX_ALL_ACCESS, SID), ((0, 0), MUTEX_ALL_ACCESS, SYSTEM)]),
     "inherited or inheritable ACE"),
    # Missing permissions: only one ACE, or none.
    (FakeSecurity(aces=[((0, 0), MUTEX_ALL_ACCESS, SID)]), "unexpected number of ACEs"),
    (FakeSecurity(aces=[]), "unexpected number of ACEs"),
    # Missing, NULL or unprotected DACL.
    (FakeSecurity(control=GOOD_CONTROL & ~0x0004), "no DACL"),
    (FakeSecurity(dacl_is_null=True), "no DACL"),
    (FakeSecurity(control=GOOD_CONTROL & ~0x1000), "DACL is not protected from inheritance"),
    # Owner mismatch.
    (FakeSecurity(owner="S-1-5-21-9-9-9-9"), "owner is not this user"),
    # Inspection failures.
    (FakeSecurity(fail="GetSecurityInfo"), "security descriptor could not be read"),
    (FakeSecurity(fail="control"), "security descriptor could not be read"),
    (FakeSecurity(fail="sid"), "security descriptor could not be read"),
    (FakeSecurity(aces=[("malformed",), ((0, 0), MUTEX_ALL_ACCESS, SYSTEM)]), "security descriptor could not be read"),
])
def test_an_unexpected_descriptor_is_rejected_and_never_waited_on(security, reason, caplog):
    mutex, event = mutex_with(security)
    assert mutex.descriptor_problem("handle") == reason
    with pytest.raises(OwnershipRegistryError):
        with mutex.held():
            pytest.fail("the protected section must not run")
    assert kinds(event) == ["create", "close"]            # not waited on, not released, handle closed
    assert SID not in caplog.text                          # the rejection reason never contains a SID


def test_a_rejected_mutex_is_never_repaired_or_replaced():
    security = FakeSecurity(aces=good_aces() + [((0, 0), MUTEX_ALL_ACCESS, "S-1-1-0")])
    mutex, event = mutex_with(security)
    with pytest.raises(OwnershipRegistryError):
        with mutex.held():
            pass
    assert [call[0] for call in event.calls].count("create") == 1  # no second, "fixed" object
    assert not hasattr(security, "SetSecurityInfo")
