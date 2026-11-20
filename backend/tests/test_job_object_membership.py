"""Children must never run outside their Job Object, and a failed assignment must leave no orphan."""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from app.runtime import process as process_module
from app.runtime.process import WindowsJobObject, spawn_in_job

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows Job Objects")

SLEEPER = "import os,sys,time; open(sys.argv[1],'w').write(str(os.getpid())); time.sleep(120)"


def _alive(pid: int) -> bool:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    code = ctypes.c_ulong()
    kernel.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))
    kernel.CloseHandle(ctypes.c_void_p(handle))
    return code.value == 259  # STILL_ACTIVE


def _wait_dead(pid: int, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return False


def _processes_with_marker(marker: str) -> list[str]:
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         f"Get-CimInstance Win32_Process | Where-Object {{ $_.CommandLine -like '*{marker}*' "
         "-and $_.Name -ne 'powershell.exe' } | ForEach-Object { $_.ProcessId }"],
        capture_output=True, text=True, check=False,
    )
    return completed.stdout.split()


def _start(tmp_path: Path, job: object, marker: str):
    log = (tmp_path / "child.log").open("ab")
    try:
        return spawn_in_job(
            Path(sys.executable), ["-c", SLEEPER, str(tmp_path / "pid.txt"), marker], tmp_path,
            dict(os.environ), log.fileno(), job,  # type: ignore[arg-type]
        )
    finally:
        log.close()


def _wait_pid_file(tmp_path: Path) -> int:
    path = tmp_path / "pid.txt"
    deadline = time.monotonic() + 30
    while not (path.is_file() and path.read_text()):
        assert time.monotonic() < deadline, "child never started"
        time.sleep(0.05)
    return int(path.read_text())


@pytest.mark.parametrize("atomic", [True, False])
def test_child_starts_inside_the_job_and_dies_when_the_job_closes(tmp_path, monkeypatch, atomic):
    monkeypatch.setattr(process_module, "_JOB_LIST_SUPPORTED", atomic)
    job = WindowsJobObject()
    child = _start(tmp_path, job, f"m-{uuid.uuid4().hex}")
    try:
        interpreter_pid = _wait_pid_file(tmp_path)
        assert job.active_processes() >= 1
    finally:
        job.close()
    assert _wait_dead(interpreter_pid), "closing the job did not kill the child tree"
    child.close()


def test_atomic_creation_with_an_unusable_job_starts_no_process(tmp_path, monkeypatch):
    monkeypatch.setattr(process_module, "_JOB_LIST_SUPPORTED", True)

    class BrokenJob:
        handle = 0x0BADF00D  # not a valid Job Object handle

    marker = f"m-{uuid.uuid4().hex}"
    with pytest.raises(OSError):
        _start(tmp_path, BrokenJob(), marker)
    time.sleep(0.5)
    assert _processes_with_marker(marker) == []
    assert not (tmp_path / "pid.txt").exists()


def test_failed_fallback_assignment_terminates_and_reaps_the_exact_child(tmp_path, monkeypatch):
    monkeypatch.setattr(process_module, "_JOB_LIST_SUPPORTED", False)
    seen: list[int] = []

    def failing_assign(job_handle: int, process_handle: int) -> None:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetProcessId.argtypes = [ctypes.c_void_p]
        kernel.GetProcessId.restype = ctypes.c_uint32
        seen.append(int(kernel.GetProcessId(ctypes.c_void_p(process_handle))))
        assert _alive(seen[-1])  # created, suspended, not yet in the job
        raise OSError("simulated AssignProcessToJobObject failure")

    monkeypatch.setattr(process_module, "_assign_process_to_job", failing_assign)
    marker = f"m-{uuid.uuid4().hex}"
    job = WindowsJobObject()
    try:
        with pytest.raises(OSError, match="simulated"):
            _start(tmp_path, job, marker)
    finally:
        job.close()
    assert len(seen) == 1
    assert not _alive(seen[0]), "the child whose assignment failed is still running"
    assert _processes_with_marker(marker) == []
    assert not (tmp_path / "pid.txt").exists(), "the child ran code before it was in the job"
