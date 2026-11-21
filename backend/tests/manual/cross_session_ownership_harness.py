"""Cross-session verification harness for the credential-ownership lock (manual, Windows only).

Proves that the ownership mutex is shared by *different logon sessions of the same Windows user*
(the P1 fix), which an automated test cannot do without signing in a second session. It touches no
credential, no production registry value and not the production lock: it uses the production mutex
naming with the extra suffix ``.cross-session-check``.

Manual procedure (same Windows user, two genuinely separate logon sessions):

1. Session A (for example the console session), from ``backend``::

       uv run --frozen python -m tests.manual.cross_session_ownership_harness hold --seconds 120 --out C:\\Temp\\gta6-xs

2. Start a second session for the same user, for example a Remote Desktop connection to this
   machine (or ``mstsc /v:localhost`` where loopback RDP is allowed), or a fast-user-switch
   session; both must show different session IDs. Within the 120 seconds, in session B::

       uv run --frozen python -m tests.manual.cross_session_ownership_harness probe --out C:\\Temp\\gta6-xs

3. Expected: ``probe`` reports ``global_lock_blocked: true`` (it waited and timed out because session
   A holds the global mutex) and ``local_lock_blocked: false`` (a ``Local\\`` mutex of the same name
   would not have protected anything). The output directory then holds ``hold.json`` and
   ``probe.json`` with both session IDs; they must differ for the test to count as cross-session.
4. ``summarize --out C:\\Temp\\gta6-xs`` prints PASS or FAIL from the two JSON files.

The ``confirm`` mode is used by the automated multi-process test: it runs a real ownership
confirmation against a temporary HKCU key, with a deliberately slow read to widen the race window.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
import time
from ctypes import wintypes
from pathlib import Path

SUFFIX = ".cross-session-check"


def session_id() -> int:
    """The Windows session ID of this process (ProcessIdToSessionId)."""
    value = wintypes.DWORD()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    if not kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(value)):
        raise OSError(ctypes.get_last_error(), "ProcessIdToSessionId failed")
    return int(value.value)


def _registry(key_path: str, suffix: str, timeout_ms: int):
    from app.ai.ownership import WindowsOwnershipRegistry

    return WindowsOwnershipRegistry(key_path, suffix, timeout_ms=timeout_ms)


def _write(out: Path, name: str, data: dict) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / name).write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(json.dumps(data))


def hold(args) -> int:
    registry = _registry(r"Software\GTA6MediaStudio-unused", args.suffix, 15_000)
    with registry.lock():
        _write(Path(args.out), "hold.json", {
            "mode": "hold", "session_id": session_id(), "pid": os.getpid(), "mutex": registry.mutex_name,
            "held_from": time.time(), "seconds": args.seconds,
        })
        if args.ready:
            Path(args.ready).write_text("ready", encoding="utf-8")
        time.sleep(args.seconds)
    return 0


def _local_blocked(name: str, timeout_ms: int) -> bool:
    """Whether a session-local mutex with the same tail would block (it should not across sessions)."""
    import win32api
    import win32event

    handle = win32event.CreateMutex(None, False, "Local\\" + name.split("\\", 1)[1])
    try:
        result = win32event.WaitForSingleObject(handle, timeout_ms)
        if result in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED):
            win32event.ReleaseMutex(handle)
            return False
        return True
    finally:
        win32api.CloseHandle(handle)


def probe(args) -> int:
    from app.ai.ownership import OwnershipRegistryError

    registry = _registry(r"Software\GTA6MediaStudio-unused", args.suffix, args.timeout_ms)
    started = time.monotonic()
    try:
        with registry.lock():
            blocked = False
    except OwnershipRegistryError:
        blocked = True
    data = {
        "mode": "probe", "session_id": session_id(), "pid": os.getpid(), "mutex": registry.mutex_name,
        "global_lock_blocked": blocked, "waited_seconds": round(time.monotonic() - started, 2),
        "local_lock_blocked": _local_blocked(registry.mutex_name, 500) if args.local else None,
    }
    _write(Path(args.out), "probe.json", data)
    return 0


def summarize(args) -> int:
    out = Path(args.out)
    held = json.loads((out / "hold.json").read_text(encoding="utf-8"))
    probed = json.loads((out / "probe.json").read_text(encoding="utf-8"))
    cross = held["session_id"] != probed["session_id"]
    ok = cross and held["mutex"] == probed["mutex"] and probed["global_lock_blocked"] is True
    print(json.dumps({"hold_session": held["session_id"], "probe_session": probed["session_id"],
                      "different_sessions": cross, "global_lock_blocked": probed["global_lock_blocked"],
                      "local_lock_blocked": probed.get("local_lock_blocked"),
                      "result": "PASS" if ok else ("NOT CROSS-SESSION" if not cross else "FAIL")}))
    return 0 if ok else 1


def confirm(args) -> int:
    """Confirm ownership of a copied, unconfirmed data root (used by the multi-process race test)."""
    from app.ai.ownership import CredentialOwnership, OwnershipActionError
    from app.db.engine import Database

    registry = _registry(args.key, args.suffix, 30_000)
    real_read = registry.read

    def slow_read(name):
        value = real_read(name)
        time.sleep(args.delay)  # widen the read → write window
        return value

    registry.read = slow_read
    if not args.locked:
        from contextlib import nullcontext

        registry.lock = lambda: nullcontext()  # negative control only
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
    p.add_argument("--seconds", type=float, default=120)
    p.add_argument("--out", required=True)
    p.add_argument("--ready")
    p.add_argument("--suffix", default=SUFFIX)
    p.set_defaults(func=hold)
    p = commands.add_parser("probe")
    p.add_argument("--out", required=True)
    p.add_argument("--timeout-ms", type=int, default=3_000)
    p.add_argument("--suffix", default=SUFFIX)
    p.add_argument("--no-local", dest="local", action="store_false")
    p.set_defaults(func=probe)
    p = commands.add_parser("summarize")
    p.add_argument("--out", required=True)
    p.set_defaults(func=summarize)
    p = commands.add_parser("confirm")
    p.add_argument("--key", required=True)
    p.add_argument("--suffix", required=True)
    p.add_argument("--root", required=True)
    p.add_argument("--standard", required=True)
    p.add_argument("--start-at", type=float, required=True)
    p.add_argument("--delay", type=float, default=0.3)
    p.add_argument("--unlocked", dest="locked", action="store_false")
    p.set_defaults(func=confirm)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
