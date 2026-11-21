"""The manual cross-session harness must never report a false PASS.

``attempt`` is driven with fake pywin32 modules; ``evaluate`` is checked against complete, partial
and contradicting evidence. No real mutex, registry value or credential is used.
"""

from __future__ import annotations

import copy

import pytest

from tests.ai.test_ownership_lock import SID, FakeApi, FakeEvent, FakeSecurity
from tests.manual.cross_session_ownership_harness import (
    FAIL,
    INCONCLUSIVE,
    PASS,
    SUFFIX,
    Win32,
    attempt,
    evaluate,
    harness_mutex_names,
    user_identity_hash,
)

GLOBAL, LOCAL = harness_mutex_names(SID)


def clock(*values):
    iterator = iter(values)
    return lambda: next(iterator)


def win32(event: FakeEvent, owner: str = SID) -> Win32:
    return Win32(win32event=event, win32api=FakeApi(event), win32security=FakeSecurity(owner))


def kinds(event: FakeEvent) -> list[str]:
    return [call[0] for call in event.calls]


# --------------------------------------------------------------------------- classified attempts

def test_names_use_only_the_dedicated_test_suffix():
    assert GLOBAL.startswith("Global\\") and GLOBAL.endswith(SUFFIX)
    assert LOCAL.startswith("Local\\") and LOCAL.split("\\", 1)[1] == GLOBAL.split("\\", 1)[1]
    for suffix in ("", "nodot", ".a\\b"):
        with pytest.raises(ValueError):
            harness_mutex_names(SID, suffix)  # never the production lock


def test_access_denied_is_classified_and_never_counts_as_blocking():
    event = FakeEvent(create_error=OSError(5, "Access is denied"))
    result = attempt(win32(event), GLOBAL, SID, 5000)
    assert result["outcome"] == "access_denied" and result["win32_error"] == 5
    assert kinds(event) == ["create"]


def test_other_creation_errors_are_classified():
    event = FakeEvent(create_error=OSError(6, "The handle is invalid"))
    assert attempt(win32(event), GLOBAL, SID, 5000)["outcome"] == "create_error"


def test_wait_failed_is_classified_and_the_handle_closed():
    event = FakeEvent(result=FakeEvent.WAIT_FAILED)
    result = attempt(win32(event), GLOBAL, SID, 5000, clock=clock(0.0, 0.01))
    assert result["outcome"] == "wait_failed"
    assert kinds(event) == ["create", "wait", "close"]


def test_a_squatted_mutex_is_reported_as_owner_mismatch():
    event = FakeEvent()
    result = attempt(win32(event, owner="S-1-5-21-9-9-9-9"), GLOBAL, SID, 5000)
    assert result["outcome"] == "owner_mismatch" and kinds(event) == ["create", "close"]


def test_timeout_records_the_measured_wait_and_releases_nothing():
    event = FakeEvent(result=FakeEvent.WAIT_TIMEOUT)
    result = attempt(win32(event), GLOBAL, SID, 5000, clock=clock(10.0, 15.02))
    assert result["outcome"] == "timeout" and result["waited_seconds"] == 5.02
    assert kinds(event) == ["create", "wait", "close"]


@pytest.mark.parametrize("code, outcome", [(FakeEvent.WAIT_OBJECT_0, "acquired"),
                                           (FakeEvent.WAIT_ABANDONED, "abandoned")])
def test_an_acquired_mutex_is_always_released_and_closed(code, outcome):
    event = FakeEvent(result=code)
    result = attempt(win32(event), GLOBAL, SID, 5000, clock=clock(0.0, 0.0))
    assert result["outcome"] == outcome
    assert kinds(event) == ["create", "wait", "release", "close"]


def test_an_acquired_mutex_is_released_even_if_the_holder_callback_fails():
    event = FakeEvent()

    def fail(_result):
        raise RuntimeError("interrupted while holding")

    with pytest.raises(RuntimeError):
        attempt(win32(event), GLOBAL, SID, 5000, clock=clock(0.0, 0.0), on_acquired=fail)
    assert kinds(event) == ["create", "wait", "release", "close"]


# --------------------------------------------------------------------------- evaluation

USER = user_identity_hash(SID)


def good_evidence():
    hold = {"mode": "hold", "session_id": 1, "pid": 100, "user": USER, "held_from": 1000.0,
            "global": {"name": GLOBAL, "outcome": "acquired", "win32_error": None, "waited_seconds": 0.0},
            "local": {"name": LOCAL, "outcome": "acquired", "win32_error": None, "waited_seconds": 0.0}}
    hold_end = {"mode": "hold_end", "pid": 100, "released_at": 1180.0, "clean_release": True}
    probe = {"mode": "probe", "session_id": 2, "pid": 200, "user": USER, "global_timeout_ms": 5000,
             "started_at": 1050.0, "finished_at": 1056.0,
             "global": {"name": GLOBAL, "outcome": "timeout", "win32_error": None, "waited_seconds": 5.01},
             "local": {"name": LOCAL, "outcome": "acquired", "win32_error": None, "waited_seconds": 0.002}}
    return hold, hold_end, probe


def test_complete_cross_session_evidence_passes():
    assert evaluate(*good_evidence())[0] == PASS


def mutated(path: tuple, value):
    evidence = [copy.deepcopy(part) for part in good_evidence()]
    target = evidence[path[0]]
    for key in path[1:-1]:
        target = target[key]
    if value is KeyError:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    return evidence


@pytest.mark.parametrize("path, value, reason", [
    ((2, "global", "outcome"), "access_denied", "did not time out"),
    ((2, "global", "outcome"), "wait_failed", "did not time out"),
    ((2, "global", "outcome"), "create_error", "did not time out"),
    ((2, "global", "outcome"), "owner_mismatch", "did not time out"),
    ((2, "global", "outcome"), "acquired", "did not time out"),       # immediate acquisition
    ((2, "global", "outcome"), "abandoned", "did not time out"),
    ((2, "global", "waited_seconds"), 0.4, "inconsistent"),           # timeout too early
    ((2, "global", "waited_seconds"), 30.0, "inconsistent"),
    ((2, "global_timeout_ms"), 1000, "different Global timeout"),
    ((2, "global", "win32_error"), 5, "Win32 error 5"),
    ((2, "local", "outcome"), "timeout", "Local control was not acquired"),
    ((2, "local", "outcome"), "access_denied", "Local control was not acquired"),
    ((2, "local", "waited_seconds"), 1.5, "Local control took too long"),
    ((2, "session_id"), 1, "same logon session"),
    ((2, "user"), "c" * 32, "same Windows user"),                     # a well-formed, different user
    ((2, "global", "name"), GLOBAL + "x", "names differ"),
    ((2, "started_at"), 900.0, "entirely while the hold process"),
    ((2, "finished_at"), 1200.0, "entirely while the hold process"),
    ((1, "clean_release"), False, "clean release"),
    ((1, "pid"), 999, "clean release"),
    ((0, "global", "outcome"), "timeout", "hold process did not acquire the Global"),
    ((0, "local", "outcome"), "access_denied", "hold process did not acquire the Local"),
])
def test_contradicting_evidence_fails(path, value, reason):
    result, reasons = evaluate(*mutated(path, value))
    assert result == FAIL, reasons
    assert any(reason in item for item in reasons), reasons


def test_a_production_or_foreign_mutex_name_fails():
    hold, end, probe = good_evidence()
    name = GLOBAL[: -len(SUFFIX)]  # the production lock name
    hold["global"]["name"] = probe["global"]["name"] = name
    result, reasons = evaluate(hold, end, probe)
    assert result == FAIL and any("dedicated cross-session test mutex" in r for r in reasons)


@pytest.mark.parametrize("missing", [0, 1, 2])
def test_missing_evidence_files_are_inconclusive(missing):
    evidence = list(good_evidence())
    evidence[missing] = None
    result, reasons = evaluate(*evidence)
    assert result == INCONCLUSIVE and "missing evidence" in reasons[0]


@pytest.mark.parametrize("path", [(0, "held_from"), (1, "released_at"), (2, "started_at"),
                                  (2, "global", "waited_seconds")])
def test_missing_measurements_are_never_a_pass(path):
    result, _reasons = evaluate(*mutated(path, KeyError))
    assert result in (FAIL, INCONCLUSIVE)


def test_missing_session_ids_are_never_a_pass():
    result, _reasons = evaluate(*mutated((2, "session_id"), KeyError))
    assert result in (FAIL, INCONCLUSIVE)


# --------------------------------------------------------------------------- confirm never touches the production lock

import argparse  # noqa: E402

import tests.manual.cross_session_ownership_harness as harness  # noqa: E402

TEST_KEY = "Software\\GTA6MediaStudio-test-" + "a" * 32 + "\\CredentialOwnership"
TEST_SUFFIX = ".test-" + "b" * 32


@pytest.fixture
def no_registry(monkeypatch):
    """Fails the test if confirm ever constructs a registry (and so a mutex)."""
    import app.ai.ownership as ownership

    constructed = []

    class Refused:
        def __init__(self, *args, **kwargs):
            constructed.append(args)
            raise AssertionError("a registry/mutex was constructed")

    monkeypatch.setattr(ownership, "WindowsOwnershipRegistry", Refused)
    return constructed


def confirm_args(**overrides):
    values = {"key": TEST_KEY, "suffix": TEST_SUFFIX, "root": "C:\\nowhere", "standard": "C:\\nowhere-std",
              "start_at": 0.0, "delay": 0.0}
    values.update(overrides)
    return argparse.Namespace(**values)


@pytest.mark.parametrize("suffix", [
    "",                        # the production mutex itself
    None,                      # missing
    SUFFIX,                    # the manual cross-session suffix is not a per-test suffix
    ".test-",                  # no identifier
    ".test-" + "A" * 32,       # not lowercase hex
    ".test-" + "a" * 31,
    ".test-" + "a" * 33,
    "test-" + "a" * 32,        # no leading dot
    ".test-" + "a" * 32 + "\\x",
    ".production",
])
def test_confirm_refuses_any_non_test_suffix_before_creating_a_mutex(no_registry, suffix):
    with pytest.raises(SystemExit):
        harness.confirm(confirm_args(suffix=suffix))
    assert no_registry == []


def test_confirm_refuses_a_missing_suffix_attribute(no_registry):
    args = confirm_args()
    del args.suffix
    with pytest.raises(SystemExit):
        harness.confirm(args)
    assert no_registry == []


@pytest.mark.parametrize("key", [
    "",
    None,
    "Software\\GTA6MediaStudio\\CredentialOwnership",                     # the production key
    "Software\\GTA6MediaStudio-test-" + "a" * 32,                          # parent only
    "Software\\GTA6MediaStudio-test-" + "A" * 32 + "\\CredentialOwnership",
    "Software\\GTA6MediaStudio-test-x\\CredentialOwnership",
    "Software\\GTA6MediaStudio-test-" + "a" * 32 + "\\CredentialOwnership\\more",
    "SOFTWARE\\GTA6MediaStudio-test-" + "a" * 32 + "\\CredentialOwnership",
])
def test_confirm_refuses_a_malformed_temporary_registry_key(no_registry, key):
    with pytest.raises(SystemExit):
        harness.confirm(confirm_args(key=key))
    assert no_registry == []


def test_the_production_suffix_cannot_reach_the_production_mutex_through_the_cli(no_registry):
    with pytest.raises(SystemExit):
        harness.main(["confirm", "--key", TEST_KEY, "--suffix", "", "--root", "C:\\x", "--standard", "C:\\y",
                      "--start-at", "0"])
    assert no_registry == []


def test_a_valid_test_target_passes_validation():
    harness.validate_confirm_target(TEST_KEY, TEST_SUFFIX)  # does not raise


# --------------------------------------------------------------------------- malformed evidence

@pytest.mark.parametrize("path, value, reason", [
    ((0, "mode"), "probe", "hold.json is not a hold record"),
    ((1, "mode"), "hold", "hold_end.json is not a hold_end record"),
    ((2, "mode"), KeyError, "probe.json is not a probe record"),
    ((0, "user"), 123, "hold.json has no valid user identity hash"),
    ((2, "user"), True, "probe.json has no valid user identity hash"),
    ((2, "user"), "A" * 32, "probe.json has no valid user identity hash"),
    ((0, "user"), "a" * 31, "hold.json has no valid user identity hash"),
    ((0, "session_id"), True, "hold.json has no valid session ID"),
    ((2, "session_id"), False, "probe.json has no valid session ID"),
    ((2, "session_id"), -1, "probe.json has no valid session ID"),
    ((0, "session_id"), "1", "hold.json has no valid session ID"),
    ((0, "global"), "acquired", "hold.json has no global mutex record"),
    ((0, "local"), None, "hold.json has no local mutex record"),
    ((2, "global"), ["timeout"], "probe.json has no global mutex record"),
    ((2, "local"), KeyError, "probe.json has no local mutex record"),
    ((0, "pid"), True, "hold.json has no valid process ID"),
    ((1, "pid"), 0, "hold_end.json has no valid process ID"),
    ((2, "pid"), -5, "probe.json has no valid process ID"),
    ((2, "pid"), "200", "probe.json has no valid process ID"),
])
def test_malformed_evidence_fails(path, value, reason):
    result, reasons = evaluate(*mutated(path, value))
    assert result == FAIL and reason in reasons, reasons


def test_matching_malformed_identities_do_not_pass():
    """Equal but invalid identities (both integers, both booleans) are not the same user."""
    for value in (7, True):
        evidence = mutated((0, "user"), value)
        evidence[2]["user"] = value
        assert evaluate(*evidence)[0] == FAIL


def test_session_id_zero_is_valid_and_valid_evidence_still_passes():
    hold, end, probe = good_evidence()
    hold["session_id"] = 0  # session 0 is a valid (if unusual) session ID
    assert evaluate(hold, end, probe)[0] == PASS
    assert evaluate(*good_evidence())[0] == PASS
