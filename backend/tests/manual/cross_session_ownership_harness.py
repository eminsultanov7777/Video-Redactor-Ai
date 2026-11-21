"""Cross-session verification harness for the credential-ownership lock (manual, Windows only).

Proves that the ownership mutex is shared by *different logon sessions of the same Windows user*,
which an automated test cannot do without signing in a second session. It touches no credential,
no registry value and not the production lock: the mutexes use the production naming with the
dedicated suffix ``.cross-session-check`` (``SUFFIX``), which is enforced.

What is measured
----------------

* ``hold`` (session A) acquires the per-user **Global** test mutex *and* a **Local** mutex with the same
  tail, records its session ID, a hash of the user identity (never the raw SID) and the time window it
  held both, and writes ``hold.json`` when acquired and ``hold_end.json`` after releasing.
* ``probe`` (session B) classifies each attempt precisely:

  * Global: ``timeout`` is the only outcome that counts as blocking, and only after waiting for about the
    configured timeout. ``acquired``, ``abandoned``, ``wait_failed``, ``access_denied``, ``create_error``
    and ``owner_mismatch`` are recorded as such and never count as blocking.
  * Local control: in another session the identically named Local mutex is a *different* object, so it
    must be ``acquired`` immediately. The acquisition time is recorded.

* ``summarize`` evaluates both files with :func:`evaluate`: PASS only if every condition holds;
  missing or ambiguous evidence gives INCONCLUSIVE, contradicting evidence gives FAIL.

Manual procedure (same Windows user, two genuinely separate logon sessions)
---------------------------------------------------------------------------

Use a folder both sessions can write, for example ``C:\\Temp\\gta6-xs`` (create it first). From the
repository's ``backend`` folder:

1. Session A (for example the console session)::

       uv run --frozen python -m tests.manual.cross_session_ownership_harness hold --seconds 180 --out C:\\Temp\\gta6-xs

   Wait until it prints the ``hold`` line (both mutexes acquired).
2. Open a second logon session of the **same** Windows account while A keeps running: a Remote
   Desktop connection to this computer, or Switch user and sign in to the same account again where
   Windows allows it. In session B, from ``backend``::

       uv run --frozen python -m tests.manual.cross_session_ownership_harness probe --out C:\\Temp\\gta6-xs

   It waits about 5 seconds on the Global mutex (expected: ``timeout``) and then tries the Local mutex
   (expected: ``acquired`` in well under a second).
3. Wait until session A prints its ``hold_end`` line (after 180 seconds), then in either session::

       uv run --frozen python -m tests.manual.cross_session_ownership_harness summarize --out C:\\Temp\\gta6-xs

   Exit code 0 and ``"result": "PASS"`` only if: two different session IDs, the same user identity hash,
   the identical Global mutex name with the test suffix, a Global ``timeout`` after about 5 seconds, a
   Local acquisition within 1 second, the probe entirely inside the hold window, and no unexpected
   Win32 error. Exit code 1 for FAIL, 2 for INCONCLUSIVE.
4. Optionally record it in the test suite: set ``STUDIO_CROSS_SESSION_EVIDENCE=C:\\Temp\\gta6-xs`` and run
   ``STUDIO_RUN_WINDOWS_CREDENTIAL_INTEGRATION=1`` tests; the evidence test applies the same evaluation.

The ``confirm`` mode is used by the automated multi-process race test (temporary HKCU key only).
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import importlib
import json
import os
import re
import sys
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

SUFFIX = ".cross-session-check"
GLOBAL_TIMEOUT_MS = 5_000
LOCAL_TIMEOUT_MS = 2_000
#: The Global wait must last at least this share of the configured timeout to count as a real wait.
MIN_WAIT_FRACTION = 0.9
#: ...and not much longer (a far longer wait means the measurement is not about this timeout).
MAX_WAIT_SLACK_SECONDS = 3.0
#: The Local control must be acquired within this many seconds.
LOCAL_MAX_SECONDS = 1.0
_ERROR_ACCESS_DENIED = 5

#: ``confirm`` only ever runs against the per-test mutex suffix and temporary registry key that the
#: multi-process tests create: ``.test-<32 hex>`` and ``Software\GTA6MediaStudio-test-<32 hex>\CredentialOwnership``.
CONFIRM_SUFFIX_PATTERN = re.compile(r"\.test-[0-9a-f]{32}")
CONFIRM_KEY_PATTERN = re.compile(r"Software\\GTA6MediaStudio-test-[0-9a-f]{32}\\CredentialOwnership")
USER_HASH_PATTERN = re.compile(r"[0-9a-f]{32}")


def validate_confirm_target(key: object, suffix: object) -> None:
    """Refuse anything but a temporary test key and a per-test mutex suffix (never the production lock)."""
    if not isinstance(suffix, str) or CONFIRM_SUFFIX_PATTERN.fullmatch(suffix) is None:
        raise SystemExit("confirm only runs with a per-test mutex suffix (.test-<32 lowercase hex>)")
    if not isinstance(key, str) or CONFIRM_KEY_PATTERN.fullmatch(key) is None:
        raise SystemExit("confirm only runs against a temporary test registry key")

PASS, FAIL, INCONCLUSIVE = "PASS", "FAIL", "INCONCLUSIVE"


# --------------------------------------------------------------------------- identity and names

def session_id() -> int:
    """The Windows session ID of this process (ProcessIdToSessionId)."""
    value = wintypes.DWORD()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    if not kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(value)):
        raise OSError(ctypes.get_last_error(), "ProcessIdToSessionId failed")
    return int(value.value)


def user_identity_hash(sid: str) -> str:
    """Compares Windows identities across sessions without revealing the SID."""
    return hashlib.sha256(("gta6-cross-session-user:" + sid).encode("ascii")).hexdigest()[:32]


def harness_mutex_names(sid: str, suffix: str = SUFFIX) -> tuple[str, str]:
    """(Global name, Local name) for the dedicated test suffix; the production lock is never used."""
    from app.ai.ownership import user_mutex_name

    if not suffix or not suffix.startswith(".") or "\\" in suffix:
        raise ValueError("a dedicated test suffix is required")
    global_name = user_mutex_name(sid, suffix)
    return global_name, "Local\\" + global_name.split("\\", 1)[1]


def _win32_error(exc: BaseException) -> int | None:
    code = getattr(exc, "winerror", None)
    if isinstance(code, int):
        return code
    args = getattr(exc, "args", ())
    return args[0] if args and isinstance(args[0], int) else None


class Win32:
    """The pywin32 modules used here (injectable for tests)."""

    def __init__(self, win32event=None, win32api=None, win32security=None) -> None:
        self.event = win32event or importlib.import_module("win32event")
        self.api = win32api or importlib.import_module("win32api")
        self.security = win32security or importlib.import_module("win32security")


# --------------------------------------------------------------------------- one classified attempt

def attempt(win32: Win32, name: str, sid: str, timeout_ms: int, *, hold_for: float = 0.0,
            check_owner: bool = True, clock=time.monotonic, on_acquired=None) -> dict[str, Any]:
    """Try to acquire ``name`` once and classify the outcome precisely. Always releases and closes.

    Outcomes: ``acquired``, ``abandoned``, ``timeout``, ``wait_failed``, ``access_denied``,
    ``create_error``, ``owner_mismatch``, ``wait_error``. ``waited_seconds`` is the measured wait.
    """
    from app.ai.ownership import mutex_sddl

    result: dict[str, Any] = {"name": name, "outcome": None, "win32_error": None, "waited_seconds": None}
    try:
        descriptor = win32.security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            mutex_sddl(sid), win32.security.SDDL_REVISION_1)
        attributes = win32.security.SECURITY_ATTRIBUTES()
        attributes.SECURITY_DESCRIPTOR = descriptor
        attributes.bInheritHandle = False
        handle = win32.event.CreateMutex(attributes, False, name)
    except Exception as exc:
        code = _win32_error(exc)
        result.update(outcome="access_denied" if code == _ERROR_ACCESS_DENIED else "create_error", win32_error=code)
        return result
    acquired = False
    try:
        if check_owner:
            try:
                info = win32.security.GetSecurityInfo(handle, win32.security.SE_KERNEL_OBJECT,
                                                      win32.security.OWNER_SECURITY_INFORMATION)
                owner = win32.security.ConvertSidToStringSid(info.GetSecurityDescriptorOwner())
            except Exception as exc:
                result.update(outcome="owner_mismatch", win32_error=_win32_error(exc))
                return result
            if owner != sid:
                result.update(outcome="owner_mismatch")
                return result
        started = clock()
        try:
            code = win32.event.WaitForSingleObject(handle, timeout_ms)
        except Exception as exc:
            result.update(outcome="wait_error", win32_error=_win32_error(exc),
                          waited_seconds=round(clock() - started, 3))
            return result
        result["waited_seconds"] = round(clock() - started, 3)
        if code == win32.event.WAIT_OBJECT_0:
            result["outcome"], acquired = "acquired", True
        elif code == win32.event.WAIT_ABANDONED:
            result["outcome"], acquired = "abandoned", True
        elif code == win32.event.WAIT_TIMEOUT:
            result["outcome"] = "timeout"
        else:
            result["outcome"] = "wait_failed"
            try:
                result["win32_error"] = win32.api.GetLastError()
            except Exception:
                pass
        if acquired:
            if on_acquired is not None:
                on_acquired(result)  # the classified result so far (the mutex is held)
            if hold_for:
                time.sleep(hold_for)
        return result
    finally:
        if acquired:
            win32.event.ReleaseMutex(handle)
        win32.api.CloseHandle(handle)


# --------------------------------------------------------------------------- evaluation

def _is_int(value: object, minimum: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= minimum


def structure_problems(hold: dict, hold_end: dict, probe: dict) -> list[str]:
    """Malformed evidence (record types, modes, identities, session IDs, PIDs) is never a PASS."""
    problems: list[str] = []
    for label, data, mode in (("hold", hold, "hold"), ("hold_end", hold_end, "hold_end"), ("probe", probe, "probe")):
        if data.get("mode") != mode:
            problems.append(f"{label}.json is not a {mode} record")
        if not _is_int(data.get("pid"), 1):
            problems.append(f"{label}.json has no valid process ID")
    for label, data in (("hold", hold), ("probe", probe)):
        user = data.get("user")
        if not isinstance(user, str) or USER_HASH_PATTERN.fullmatch(user) is None:
            problems.append(f"{label}.json has no valid user identity hash")
        if not _is_int(data.get("session_id"), 0):
            problems.append(f"{label}.json has no valid session ID")
        for part in ("global", "local"):
            if not isinstance(data.get(part), dict):
                problems.append(f"{label}.json has no {part} mutex record")
    return problems


def evaluate(hold: dict | None, hold_end: dict | None, probe: dict | None, *,
             global_timeout_ms: int = GLOBAL_TIMEOUT_MS) -> tuple[str, list[str]]:
    """PASS only if every condition holds; missing evidence → INCONCLUSIVE; contradiction → FAIL."""
    missing = [name for name, data in (("hold.json", hold), ("hold_end.json", hold_end), ("probe.json", probe))
               if not isinstance(data, dict)]
    if missing:
        return INCONCLUSIVE, [f"missing evidence: {', '.join(missing)}"]
    malformed = structure_problems(hold, hold_end, probe)
    if malformed:
        return FAIL, malformed
    failures: list[str] = []
    unclear: list[str] = []

    def number(data: dict, key: str):
        value = data.get(key)
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None

    # Hold process: both mutexes acquired and held for the whole probe.
    if hold.get("global", {}).get("outcome") not in ("acquired", "abandoned"):
        failures.append("the hold process did not acquire the Global mutex")
    if hold.get("local", {}).get("outcome") not in ("acquired", "abandoned"):
        failures.append("the hold process did not acquire the Local mutex")
    held_from, released_at = number(hold, "held_from"), number(hold_end, "released_at")
    probe_from, probe_to = number(probe, "started_at"), number(probe, "finished_at")
    if None in (held_from, released_at, probe_from, probe_to):
        unclear.append("hold or probe timestamps are missing")
    elif not (held_from <= probe_from and probe_to <= released_at):
        failures.append("the probe did not run entirely while the hold process held both mutexes")
    if hold_end.get("pid") != hold.get("pid") or hold_end.get("clean_release") is not True:
        failures.append("the hold process did not report a clean release")

    # Sessions and identity.
    hold_session, probe_session = hold.get("session_id"), probe.get("session_id")
    if not isinstance(hold_session, int) or not isinstance(probe_session, int):
        unclear.append("session IDs are missing")
    elif hold_session == probe_session:
        failures.append(f"both runs were in the same logon session ({hold_session}): not cross-session evidence")
    if not hold.get("user") or hold.get("user") != probe.get("user"):
        failures.append("the runs were not made by the same Windows user (identity hashes differ or are missing)")

    # Global mutex: identical test name and a real timeout of the configured length.
    global_name = hold.get("global", {}).get("name")
    if not global_name or global_name != probe.get("global", {}).get("name"):
        failures.append("the Global mutex names differ or are missing")
    elif not str(global_name).startswith("Global\\") or not str(global_name).endswith(SUFFIX):
        failures.append("the Global mutex is not the dedicated cross-session test mutex")
    outcome = probe.get("global", {}).get("outcome")
    waited = number(probe.get("global", {}), "waited_seconds")
    if outcome != "timeout":
        failures.append(f"the Global probe did not time out (outcome: {outcome})")
    elif waited is None:
        unclear.append("the Global wait duration is missing")
    elif not (global_timeout_ms / 1000 * MIN_WAIT_FRACTION <= waited <= global_timeout_ms / 1000 + MAX_WAIT_SLACK_SECONDS):
        failures.append(f"the Global wait ({waited}s) is inconsistent with the {global_timeout_ms} ms timeout")
    if probe.get("global_timeout_ms") != global_timeout_ms:
        failures.append("the probe used a different Global timeout than the evaluation expects")

    # Local control: a different object in another session, acquired immediately.
    local = probe.get("local", {})
    local_seconds = number(local, "waited_seconds")
    if local.get("name") != hold.get("local", {}).get("name") or not local.get("name"):
        failures.append("the Local mutex names differ or are missing")
    if local.get("outcome") != "acquired":
        failures.append(f"the Local control was not acquired (outcome: {local.get('outcome')})")
    elif local_seconds is None or local_seconds > LOCAL_MAX_SECONDS:
        failures.append(f"the Local control took too long ({local_seconds}s)")

    # No unexpected Win32 error anywhere.
    for label, part in (("hold Global", hold.get("global", {})), ("hold Local", hold.get("local", {})),
                        ("probe Global", probe.get("global", {})), ("probe Local", local)):
        if part.get("win32_error") is not None:
            failures.append(f"{label} reported Win32 error {part['win32_error']}")
    if failures:
        return FAIL, failures
    if unclear:
        return INCONCLUSIVE, unclear
    return PASS, ["cross-session blocking verified"]


# --------------------------------------------------------------------------- commands

def _current_sid() -> str:
    from app.storage.acl import current_user_sid

    return current_user_sid()


def _write(out: Path, name: str, data: dict) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / name).write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(json.dumps(data))


def hold(args, win32: Win32 | None = None) -> int:
    win32 = win32 or Win32()
    sid = _current_sid()
    global_name, local_name = harness_mutex_names(sid, args.suffix)
    out = Path(args.out)
    for stale in ("hold.json", "hold_end.json", "probe.json"):
        (out / stale).unlink(missing_ok=True)
    record: dict[str, Any] = {"mode": "hold", "session_id": session_id(), "pid": os.getpid(),
                              "user": user_identity_hash(sid), "seconds": args.seconds}

    def with_local(global_result):
        record["global"] = dict(global_result)

        def held(local_result):
            record["local"] = dict(local_result)
            record["held_from"] = time.time()
            _write(out, "hold.json", record)
            if args.ready:
                Path(args.ready).write_text("ready", encoding="utf-8")
            time.sleep(args.seconds)

        local = attempt(win32, local_name, sid, 10_000, on_acquired=held)
        record["local"] = local

    record["global"] = attempt(win32, global_name, sid, 10_000, on_acquired=with_local)
    clean = record["global"]["outcome"] in ("acquired", "abandoned") and \
        record.get("local", {}).get("outcome") in ("acquired", "abandoned")
    if "held_from" not in record:
        _write(out, "hold.json", record)  # failed acquisition: evidence of the failure
    _write(out, "hold_end.json", {"mode": "hold_end", "pid": os.getpid(), "released_at": time.time(),
                                  "clean_release": clean})
    return 0 if clean else 1


def probe(args, win32: Win32 | None = None) -> int:
    win32 = win32 or Win32()
    sid = _current_sid()
    global_name, local_name = harness_mutex_names(sid, args.suffix)
    record: dict[str, Any] = {"mode": "probe", "session_id": session_id(), "pid": os.getpid(),
                              "user": user_identity_hash(sid), "global_timeout_ms": args.timeout_ms,
                              "started_at": time.time()}
    record["global"] = attempt(win32, global_name, sid, args.timeout_ms)
    record["local"] = attempt(win32, local_name, sid, LOCAL_TIMEOUT_MS)
    record["finished_at"] = time.time()
    _write(Path(args.out), "probe.json", record)
    return 0


def _load(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def summarize(args) -> int:
    out = Path(args.out)
    hold_data, end_data, probe_data = (_load(out / name) for name in ("hold.json", "hold_end.json", "probe.json"))
    result, reasons = evaluate(hold_data, end_data, probe_data, global_timeout_ms=args.timeout_ms)
    print(json.dumps({
        "result": result, "reasons": reasons,
        "hold_session": (hold_data or {}).get("session_id"), "probe_session": (probe_data or {}).get("session_id"),
        "global_outcome": ((probe_data or {}).get("global") or {}).get("outcome"),
        "global_waited_seconds": ((probe_data or {}).get("global") or {}).get("waited_seconds"),
        "local_outcome": ((probe_data or {}).get("local") or {}).get("outcome"),
        "local_waited_seconds": ((probe_data or {}).get("local") or {}).get("waited_seconds"),
    }, indent=2))
    return {PASS: 0, FAIL: 1, INCONCLUSIVE: 2}[result]


def confirm(args) -> int:
    """Confirm ownership of a copied, unconfirmed data root (used by the multi-process race test)."""
    from app.ai.ownership import CredentialOwnership, OwnershipActionError, WindowsOwnershipRegistry
    from app.db.engine import Database

    # Validated before any registry or mutex object is constructed.
    validate_confirm_target(getattr(args, "key", None), getattr(args, "suffix", None))
    registry = WindowsOwnershipRegistry(args.key, args.suffix, timeout_ms=30_000)
    real_read = registry.read

    def slow_read(name):
        value = real_read(name)
        time.sleep(args.delay)  # widen the read → write window
        return value

    registry.read = slow_read
    database = Database(Path(args.root) / "db" / "studio.sqlite")
    ownership = CredentialOwnership(database, Path(args.root), lambda: registry, standard_root=Path(args.standard))
    while time.time() < args.start_at:
        time.sleep(0.005)
    try:
        status = ownership.confirm_original().status.value
    except OwnershipActionError:
        status = "refused"
    finally:
        database.dispose()
    print(json.dumps({"root": args.root, "status": status, "session_id": session_id(), "pid": os.getpid()}))
    return 0


def main(argv: list[str] | None = None) -> int:
    if sys.platform != "win32":
        print("Windows only", file=sys.stderr)
        return 2
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("hold")
    p.add_argument("--seconds", type=float, default=180)
    p.add_argument("--out", required=True)
    p.add_argument("--ready")
    p.add_argument("--suffix", default=SUFFIX)
    p.set_defaults(func=hold)
    p = commands.add_parser("probe")
    p.add_argument("--out", required=True)
    p.add_argument("--timeout-ms", type=int, default=GLOBAL_TIMEOUT_MS)
    p.add_argument("--suffix", default=SUFFIX)
    p.set_defaults(func=probe)
    p = commands.add_parser("summarize")
    p.add_argument("--out", required=True)
    p.add_argument("--timeout-ms", type=int, default=GLOBAL_TIMEOUT_MS)
    p.set_defaults(func=summarize)
    p = commands.add_parser("confirm")
    p.add_argument("--key", required=True)
    p.add_argument("--suffix", required=True)
    p.add_argument("--root", required=True)
    p.add_argument("--standard", required=True)
    p.add_argument("--start-at", type=float, required=True)
    p.add_argument("--delay", type=float, default=0.3)
    p.set_defaults(func=confirm)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
