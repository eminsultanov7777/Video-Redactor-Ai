"""One no-shell subprocess path with process-tree containment and bounded waits."""

from __future__ import annotations

import asyncio
import ctypes
import math
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping


class SubprocessFailure(RuntimeError):
    def __init__(self, executable: Path, returncode: int, log_path: Path) -> None:
        self.executable = executable
        self.returncode = returncode
        self.log_path = log_path
        super().__init__(f"child process {executable.name} exited with code {returncode}; see {log_path}")


class SubprocessTimeout(TimeoutError):
    def __init__(self, executable: Path, timeout_seconds: float, log_path: Path) -> None:
        self.executable = executable
        self.timeout_seconds = timeout_seconds
        self.log_path = log_path
        super().__init__(f"child process {executable.name} exceeded {timeout_seconds:g}s; see {log_path}")


@dataclass(frozen=True)
class ProcessResult:
    pid: int
    returncode: int
    elapsed_seconds: float
    log_path: Path


def child_environment(source: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return only platform/runtime variables; never inherit secrets by default."""
    original = os.environ if source is None else source
    allowed = {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "COMSPEC", "PATHEXT"}
    result = {key: value for key, value in original.items() if key.upper() in allowed}
    result["PYTHONUTF8"] = "1"
    result["PYTHONIOENCODING"] = "utf-8"
    return result


def _validate_process_inputs(executable: Path, args: Iterable[str | os.PathLike[str]], cwd: Path, workspace_root: Path) -> tuple[Path, list[str], Path]:
    exe = executable.expanduser()
    if exe.suffix.lower() in {".cmd", ".bat"}:
        raise ValueError("command shims are not executable entry points")
    if not exe.is_absolute() or not exe.is_file():
        raise ValueError("executable must be an existing absolute file path")
    resolved_root = workspace_root.resolve(strict=True)
    resolved_cwd = cwd.resolve(strict=True)
    try:
        resolved_cwd.relative_to(resolved_root)
    except ValueError as exc:
        raise ValueError("child cwd must remain inside its assigned workspace") from exc
    return exe.resolve(strict=True), [os.fspath(arg) for arg in args], resolved_cwd


class WindowsJobObject:
    """Own descendants and kill them when the backend closes its handle."""

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled and os.name == "nt"
        self._handle: int | None = None
        if self.enabled:
            self._create()

    def _create(self) -> None:
        DWORD = ctypes.c_uint32
        SIZE_T = ctypes.c_size_t
        ULONG_PTR = ctypes.c_size_t
        LARGE_INTEGER = ctypes.c_longlong

        class BasicLimitInformation(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", LARGE_INTEGER),
                ("PerJobUserTimeLimit", LARGE_INTEGER),
                ("LimitFlags", DWORD),
                ("MinimumWorkingSetSize", SIZE_T),
                ("MaximumWorkingSetSize", SIZE_T),
                ("ActiveProcessLimit", DWORD),
                ("Affinity", ULONG_PTR),
                ("PriorityClass", DWORD),
                ("SchedulingClass", DWORD),
            ]

        class IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_uint64) for name in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
            )]

        class ExtendedLimitInformation(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BasicLimitInformation),
                ("IoInfo", IoCounters),
                ("ProcessMemoryLimit", SIZE_T),
                ("JobMemoryLimit", SIZE_T),
                ("PeakProcessMemoryUsed", SIZE_T),
                ("PeakJobMemoryUsed", SIZE_T),
            ]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        kernel.CreateJobObjectW.restype = ctypes.c_void_p
        kernel.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, DWORD]
        kernel.SetInformationJobObject.restype = ctypes.c_int
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel.CloseHandle.restype = ctypes.c_int
        handle = kernel.CreateJobObjectW(None, None)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        information = ExtendedLimitInformation()
        information.BasicLimitInformation.LimitFlags = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(
            handle, 9, ctypes.byref(information), ctypes.sizeof(information)
        ):
            error = ctypes.get_last_error()
            kernel.CloseHandle(handle)
            raise ctypes.WinError(error)
        self._handle = int(handle)

    def assign(self, process: subprocess.Popen[bytes]) -> None:
        if not self.enabled:
            return
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel.AssignProcessToJobObject.restype = ctypes.c_int
        process_handle = int(process._handle)  # Windows Popen exposes the native process handle.
        if not kernel.AssignProcessToJobObject(self._handle, process_handle):
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self) -> None:
        if self._handle is not None:
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel.CloseHandle.restype = ctypes.c_int
            kernel.CloseHandle(ctypes.c_void_p(self._handle))
            self._handle = None


def terminate_process_tree(process: subprocess.Popen[bytes], timeout_seconds: float = 10.0) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        taskkill = system_root / "System32" / "taskkill.exe"
        if taskkill.is_file():
            try:
                subprocess.run(
                    [str(taskkill), "/PID", str(process.pid), "/T", "/F"],
                    shell=False,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=timeout_seconds,
                    check=False,
                    env=child_environment(),
                )
            except (OSError, subprocess.SubprocessError):
                pass
    else:
        try:
            os.killpg(process.pid, 15)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        process.wait(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=timeout_seconds)


class ProcessSupervisor:
    def __init__(self, containment: WindowsJobObject | None = None) -> None:
        self.containment = containment or WindowsJobObject()
        self._children: dict[int, subprocess.Popen[bytes]] = {}

    async def run(
        self,
        executable: Path,
        args: Iterable[str | os.PathLike[str]],
        *,
        cwd: Path,
        workspace_root: Path,
        log_path: Path,
        timeout_seconds: float,
        environment: Mapping[str, str] | None = None,
        check: bool = True,
    ) -> ProcessResult:
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be finite and positive")
        exe, argv, workdir = _validate_process_inputs(executable, args, cwd, workspace_root)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        child_env = child_environment() if environment is None else child_environment(environment)
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        start = time.monotonic()
        with log_path.open("ab") as output:
            process = subprocess.Popen(
                [str(exe), *argv],
                cwd=workdir,
                env=child_env,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                shell=False,
                close_fds=True,
                creationflags=flags,
                start_new_session=os.name != "nt",
            )
            try:
                self.containment.assign(process)
            except BaseException:
                terminate_process_tree(process)
                raise
            self._children[process.pid] = process
            wait_task = asyncio.create_task(asyncio.to_thread(process.wait))
            try:
                done, _ = await asyncio.wait({wait_task}, timeout=timeout_seconds)
                if not done:
                    terminate_process_tree(process)
                    await wait_task
                    raise SubprocessTimeout(exe, timeout_seconds, log_path)
                returncode = wait_task.result()
            except asyncio.CancelledError:
                terminate_process_tree(process)
                await asyncio.shield(wait_task)
                raise
            finally:
                self._children.pop(process.pid, None)
        result = ProcessResult(process.pid, returncode, time.monotonic() - start, log_path)
        if check and returncode != 0:
            raise SubprocessFailure(exe, returncode, log_path)
        return result

    async def close(self) -> None:
        children = list(self._children.values())
        for child in children:
            terminate_process_tree(child)
        self._children.clear()
        self.containment.close()
