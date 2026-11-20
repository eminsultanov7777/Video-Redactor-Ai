from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest


pytestmark = pytest.mark.skipif(
    os.name != "nt" or os.environ.get("STUDIO_RUN_WINDOWS_SMOKE") != "1",
    reason="set STUDIO_RUN_WINDOWS_SMOKE=1 on Windows to run isolated Job Object smoke tests",
)


def _open_exact_process(pid: int, expected_creation_time: int) -> int:
    class FILETIME(ctypes.Structure):
        _fields_ = [("low", ctypes.c_uint32), ("high", ctypes.c_uint32)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.GetProcessTimes.argtypes = [ctypes.c_void_p, ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME)]
    kernel.GetProcessTimes.restype = ctypes.c_int
    handle = kernel.OpenProcess(0x0001 | 0x00100000 | 0x1000, False, pid)  # TERMINATE | SYNCHRONIZE | QUERY_LIMITED_INFORMATION
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    created, exited, kernel_time, user_time = FILETIME(), FILETIME(), FILETIME(), FILETIME()
    if not kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel_time), ctypes.byref(user_time)):
        error = ctypes.get_last_error()
        kernel.CloseHandle(handle)
        raise ctypes.WinError(error)
    actual_creation = (created.high << 32) | created.low
    if actual_creation != expected_creation_time:
        kernel.CloseHandle(handle)
        raise AssertionError(f"PID {pid} was reused: expected creation {expected_creation_time}, found {actual_creation}")
    return int(handle)


def _wait_signaled(handle: int, timeout_ms: int = 10000) -> None:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel.WaitForSingleObject.restype = ctypes.c_uint32
    result = kernel.WaitForSingleObject(ctypes.c_void_p(handle), timeout_ms)
    assert result == 0, f"exact process handle was not signaled (wait result {result:#x})"


def _terminate_if_alive(handle: int) -> None:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel.WaitForSingleObject.restype = ctypes.c_uint32
    kernel.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    kernel.TerminateProcess.restype = ctypes.c_int
    if kernel.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 0x00000102:
        # Exact test-owned HANDLE; never a process-name or global PID-tree kill.
        kernel.TerminateProcess(ctypes.c_void_p(handle), 1)
        _wait_signaled(handle)


def _launch_driver(mode: str, root: Path) -> tuple[subprocess.Popen[bytes], dict[str, int]]:
    driver_script = Path(__file__).with_name("windows_job_smoke_driver.py")
    project_root = driver_script.parents[1]
    root.mkdir(parents=True, exist_ok=True)
    driver_log = (root / "driver.log").open("wb")
    driver = subprocess.Popen(
        [sys.executable, str(driver_script), mode, str(root)],
        cwd=project_root,
        stdin=subprocess.DEVNULL,
        stdout=driver_log,
        stderr=subprocess.STDOUT,
        shell=False,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        env={**os.environ, "PYTHONUTF8": "1"},
    )
    driver_log.close()
    ready = root / "ready.json"
    deadline = time.monotonic() + 30
    try:
        while not ready.exists() and time.monotonic() < deadline:
            if driver.poll() is not None:
                detail = (root / "driver.log").read_text(encoding="utf-8", errors="replace")
                raise AssertionError(f"smoke driver exited early with {driver.returncode}: {detail}")
            time.sleep(0.025)
        assert ready.exists(), "smoke driver did not report child identities"
        return driver, json.loads(ready.read_text(encoding="utf-8"))
    except BaseException:
        if driver.poll() is None:
            driver.terminate()
            driver.wait(timeout=10)
        raise


def _open_reported_processes(record: dict[str, int]) -> list[int]:
    assert record["job_active_before_cleanup"] >= 2
    handles: list[int] = []
    try:
        handles.append(_open_exact_process(record["child_pid"], record["child_created"]))
        handles.append(_open_exact_process(record["grandchild_pid"], record["grandchild_created"]))
        return handles
    except BaseException:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        for handle in handles:
            _terminate_if_alive(handle)
            kernel.CloseHandle(ctypes.c_void_p(handle))
        raise


def test_job_close_terminates_exact_child_and_grandchild(tmp_path):
    root = tmp_path / "job-close"
    driver, record = _launch_driver("close-job", root)
    handles: list[int] = []
    try:
        handles = _open_reported_processes(record)
        (root / "close.flag").write_text("close", encoding="ascii")
        done = root / "driver-done.flag"
        deadline = time.monotonic() + 15
        while not done.exists() and time.monotonic() < deadline:
            if driver.poll() is not None:
                break
            time.sleep(0.025)
        assert done.exists(), "driver did not finish Job Object cleanup"
        for handle in handles:
            _wait_signaled(handle)
        assert driver.wait(timeout=10) == 0
    finally:
        if driver.poll() is None:
            driver.terminate()  # Popen terminates this exact driver process handle.
            driver.wait(timeout=10)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        for handle in handles:
            _terminate_if_alive(handle)
            kernel.CloseHandle(ctypes.c_void_p(handle))


def test_driver_hard_termination_closes_job_and_kills_descendants(tmp_path):
    root = tmp_path / "driver-termination"
    driver, record = _launch_driver("driver-termination", root)
    handles: list[int] = []
    try:
        handles = _open_reported_processes(record)
        driver.terminate()  # Popen uses this driver's exact process handle.
        driver.wait(timeout=10)
        for handle in handles:
            _wait_signaled(handle)
    finally:
        if driver.poll() is None:
            driver.terminate()
            driver.wait(timeout=10)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        for handle in handles:
            _terminate_if_alive(handle)
            kernel.CloseHandle(ctypes.c_void_p(handle))


@pytest.mark.parametrize("mode", ["cancel-task", "parent-exits", "timeout"])
def test_timeout_cancellation_and_direct_child_exit_clean_up_grandchild(tmp_path, mode):
    root = tmp_path / mode
    driver, record = _launch_driver(mode, root)
    handles: list[int] = []
    try:
        handles = _open_reported_processes(record)
        if mode != "timeout":
            (root / "close.flag").write_text("go", encoding="ascii")
        done = root / "driver-done.flag"
        deadline = time.monotonic() + 15
        while not done.exists() and time.monotonic() < deadline:
            if driver.poll() is not None:
                break
            time.sleep(0.025)
        assert done.exists(), f"driver did not finish {mode} cleanup"
        for handle in handles:
            _wait_signaled(handle)
        assert driver.wait(timeout=10) == 0
    finally:
        if driver.poll() is None:
            driver.terminate()
            driver.wait(timeout=10)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        for handle in handles:
            _terminate_if_alive(handle)
            kernel.CloseHandle(ctypes.c_void_p(handle))
