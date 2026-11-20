"""Dedicated opt-in driver for exact-scope Job Object smoke verification."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

from app.runtime.atomic import atomic_write_json
from app.runtime.process import ProcessSupervisor, SubprocessFailure, SubprocessTimeout


CHILD_SCRIPT = r"""
import ctypes, json, os, pathlib, subprocess, sys, time
class FILETIME(ctypes.Structure):
    _fields_ = [('low', ctypes.c_uint32), ('high', ctypes.c_uint32)]
kernel = ctypes.WinDLL('kernel32', use_last_error=True)
kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
kernel.OpenProcess.restype = ctypes.c_void_p
kernel.GetProcessTimes.argtypes = [ctypes.c_void_p, ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME)]
kernel.GetProcessTimes.restype = ctypes.c_int
kernel.CloseHandle.argtypes = [ctypes.c_void_p]
def creation(pid):
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle: raise ctypes.WinError(ctypes.get_last_error())
    try:
        created, exited, kernel_time, user_time = FILETIME(), FILETIME(), FILETIME(), FILETIME()
        if not kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel_time), ctypes.byref(user_time)):
            raise ctypes.WinError(ctypes.get_last_error())
        return (created.high << 32) | created.low
    finally: kernel.CloseHandle(handle)
state, close_flag = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
mode = sys.argv[3]
grandchild = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, shell=False)
record = {'child_pid': os.getpid(), 'child_created': creation(os.getpid()), 'grandchild_pid': grandchild.pid, 'grandchild_created': creation(grandchild.pid)}
# Publish atomically: readers poll for the file, so it must only ever appear complete.
partial = state.with_name(state.name + '.tmp-' + str(os.getpid()))
with open(partial, 'w', encoding='utf-8') as handle:
    handle.write(json.dumps(record))
    handle.flush()
    os.fsync(handle.fileno())
os.replace(partial, state)
while not close_flag.exists(): time.sleep(0.025)
if mode == 'parent-exits': sys.exit(0)
while True: time.sleep(1)
"""


async def run(mode: str, root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    state = root / "state.json"
    close_flag = root / "close.flag"
    ready = root / "ready.json"
    supervisor = ProcessSupervisor()
    timeout_seconds = 5.0 if mode == "timeout" else 600
    task = asyncio.create_task(supervisor.run(
        Path(sys.executable), ["-c", CHILD_SCRIPT, str(state), str(close_flag), mode],
        cwd=root, workspace_root=root, log_path=root / "child.log", timeout_seconds=timeout_seconds,
    ))
    deadline = time.monotonic() + 20
    while not state.exists() and not task.done() and time.monotonic() < deadline:
        await asyncio.sleep(0.025)
    if not state.exists():
        if task.done():
            await task
        raise RuntimeError("contained child did not publish its process identities")
    record = json.loads(state.read_text(encoding="utf-8"))
    managed_child = next(iter(supervisor._children.values()))
    record["job_active_before_cleanup"] = managed_child.job.active_processes()
    if record["job_active_before_cleanup"] < 2:
        raise RuntimeError("Job Object did not report the controlled child and grandchild")
    atomic_write_json(ready, record)  # the test polls for this file: publish it complete or not at all
    if mode == "timeout":
        try:
            await task
        except SubprocessTimeout:
            pass
        await supervisor.close()
        (root / "driver-done.flag").write_text("done", encoding="ascii")
    elif mode in {"close-job", "cancel-task", "parent-exits"}:
        while not close_flag.exists():
            await asyncio.sleep(0.025)
        if mode == "close-job":
            try:
                await supervisor.close()
            except SubprocessFailure:
                pass
            try:
                await task
            except SubprocessFailure:
                pass
        elif mode == "cancel-task":
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            await supervisor.close()
        else:
            await task
        (root / "driver-done.flag").write_text("done", encoding="ascii")
    elif mode == "driver-termination":
        await asyncio.Event().wait()
    else:
        raise ValueError(mode)


if __name__ == "__main__":
    import os

    asyncio.run(run(sys.argv[1], Path(sys.argv[2])))
