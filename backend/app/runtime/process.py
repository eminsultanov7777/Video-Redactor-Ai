"""No-shell child execution with per-task Windows Job Object containment."""

from __future__ import annotations

import asyncio
import ctypes
import json
import math
import os
import re
import stat
import subprocess
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import AsyncIterator, Iterable, Mapping, TypeVar

if os.name == "nt":
    import msvcrt
else:
    msvcrt = None  # type: ignore[assignment]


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
    """Return only platform/runtime variables; never inherit credentials."""
    original = os.environ if source is None else source
    allowed = {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "COMSPEC", "PATHEXT"}
    result = {key: value for key, value in original.items() if key.upper() in allowed}
    result["PYTHONUTF8"] = "1"
    result["PYTHONIOENCODING"] = "utf-8"
    return result


def _validate_process_inputs(
    executable: Path,
    args: Iterable[str | os.PathLike[str]],
    cwd: Path,
    workspace_root: Path,
) -> tuple[Path, list[str], Path]:
    exe = executable.expanduser()
    if exe.suffix.lower() in {".cmd", ".bat"}:
        raise ValueError("command shims are not executable entry points")
    if os.name == "nt" and exe.suffix.lower() != ".exe":
        raise ValueError("Windows child executable must be an .exe file")
    if not exe.is_absolute() or not exe.is_file():
        raise ValueError("executable must be an existing absolute file path")
    resolved_root = workspace_root.resolve(strict=True)
    resolved_cwd = cwd.resolve(strict=True)
    try:
        resolved_cwd.relative_to(resolved_root)
    except ValueError as exc:
        raise ValueError("child cwd must remain inside its assigned workspace") from exc
    return exe.resolve(strict=True), [os.fspath(arg) for arg in args], resolved_cwd


def _paths_overlap(left: Path, right: Path) -> bool:
    return left == right or left in right.parents or right in left.parents


def _reject_archived_workspace(root: Path) -> None:
    """Honor persistent workspace lifecycle markers across supervisor restarts."""
    manifests = [root / ".workspace.json"]
    if root.parent.name.lower() == "deliverables":
        manifests = [root.parent.parent / ".workspace.json", root / ".deliverable.json"]
    infos = []
    for path in manifests:
        try:
            infos.append(path.lstat())
        except FileNotFoundError:
            infos.append(None)
    if not any(info is not None for info in infos):
        if root.parent.name.lower() == "workspaces" and re.fullmatch(r"job_\d{8}_\d{3,}", root.name):
            raise RuntimeError("workspace lifecycle manifest is missing")
        return
    if any(info is None for info in infos):
        raise RuntimeError("workspace lifecycle manifest is incomplete")
    for path, info in zip(manifests, infos, strict=True):
        assert info is not None
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise RuntimeError("workspace lifecycle manifest is a reparse point")
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("workspace lifecycle manifest is unreadable") from exc
        if not isinstance(value, dict) or value.get("lifecycle") not in {"ACTIVE", "ARCHIVED"}:
            raise RuntimeError("workspace lifecycle manifest is invalid")
        if value["lifecycle"] == "ARCHIVED":
            raise RuntimeError("archived workspace cannot run child processes")


class WindowsJobObject:
    """A per-child Job Object; closing its handle kills all remaining members."""

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled and os.name == "nt"
        self._handle: int | None = None
        if self.enabled:
            self._create()

    @property
    def handle(self) -> int | None:
        return self._handle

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
        if not kernel.SetInformationJobObject(handle, 9, ctypes.byref(information), ctypes.sizeof(information)):
            error = ctypes.get_last_error()
            kernel.CloseHandle(handle)
            raise ctypes.WinError(error)
        self._handle = int(handle)

    def terminate(self, exit_code: int = 1) -> None:
        if not self.enabled or self._handle is None:
            return
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        kernel.TerminateJobObject.restype = ctypes.c_int
        if not kernel.TerminateJobObject(ctypes.c_void_p(self._handle), exit_code):
            raise ctypes.WinError(ctypes.get_last_error())

    def active_processes(self) -> int:
        """Query live members while retaining this exact Job Object handle."""
        if not self.enabled or self._handle is None:
            return 0

        class BasicAccountingInformation(ctypes.Structure):
            _fields_ = [
                ("TotalUserTime", ctypes.c_longlong), ("TotalKernelTime", ctypes.c_longlong),
                ("ThisPeriodTotalUserTime", ctypes.c_longlong),
                ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
                ("TotalPageFaultCount", ctypes.c_uint32), ("TotalProcesses", ctypes.c_uint32),
                ("ActiveProcesses", ctypes.c_uint32), ("TotalTerminatedProcesses", ctypes.c_uint32),
            ]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.QueryInformationJobObject.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        kernel.QueryInformationJobObject.restype = ctypes.c_int
        info = BasicAccountingInformation()
        returned = ctypes.c_uint32()
        if not kernel.QueryInformationJobObject(
            ctypes.c_void_p(self._handle), 1, ctypes.byref(info), ctypes.sizeof(info), ctypes.byref(returned)
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        return int(info.ActiveProcesses)

    def wait_empty(self, timeout_seconds: float) -> None:
        deadline = time.monotonic() + timeout_seconds
        while True:
            active = self.active_processes()
            if active == 0:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError(f"child Job Object cleanup timed out with {active} active process(es)")
            time.sleep(min(0.025, remaining))

    def close(self) -> None:
        if self._handle is None:
            return
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel.CloseHandle.restype = ctypes.c_int
        handle = self._handle
        if not kernel.CloseHandle(ctypes.c_void_p(handle)):
            raise ctypes.WinError(ctypes.get_last_error())
        self._handle = None


class _WindowsProcess:
    def __init__(self, handle: int, thread_handle: int, pid: int) -> None:
        self.handle = handle
        self.thread_handle = thread_handle
        self.pid = pid
        self._returncode: int | None = None

    def resume(self) -> None:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.ResumeThread.argtypes = [ctypes.c_void_p]
        kernel.ResumeThread.restype = ctypes.c_uint32
        if kernel.ResumeThread(ctypes.c_void_p(self.thread_handle)) == 0xFFFFFFFF:
            raise ctypes.WinError(ctypes.get_last_error())
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel.CloseHandle.restype = ctypes.c_int
        if not kernel.CloseHandle(ctypes.c_void_p(self.thread_handle)):
            raise ctypes.WinError(ctypes.get_last_error())
        self.thread_handle = 0

    def wait(self, timeout: float | None = None) -> int:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel.WaitForSingleObject.restype = ctypes.c_uint32
        milliseconds = 0xFFFFFFFF if timeout is None else min(0xFFFFFFFE, max(0, math.ceil(timeout * 1000)))
        result = kernel.WaitForSingleObject(ctypes.c_void_p(self.handle), milliseconds)
        if result == 0x00000102:
            raise subprocess.TimeoutExpired(str(self.pid), timeout)
        if result != 0:
            raise ctypes.WinError(ctypes.get_last_error())
        kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        kernel.GetExitCodeProcess.restype = ctypes.c_int
        code = ctypes.c_uint32()
        if not kernel.GetExitCodeProcess(ctypes.c_void_p(self.handle), ctypes.byref(code)):
            raise ctypes.WinError(ctypes.get_last_error())
        self._returncode = int(code.value)
        return self._returncode

    def poll(self) -> int | None:
        if self._returncode is not None:
            return self._returncode
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel.WaitForSingleObject.restype = ctypes.c_uint32
        result = kernel.WaitForSingleObject(ctypes.c_void_p(self.handle), 0)
        if result == 0x00000102:
            return None
        if result != 0:
            raise ctypes.WinError(ctypes.get_last_error())
        return self.wait(0)

    def terminate(self, exit_code: int = 1) -> None:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        kernel.TerminateProcess.restype = ctypes.c_int
        if not kernel.TerminateProcess(ctypes.c_void_p(self.handle), exit_code):
            error = ctypes.get_last_error()
            if self.poll() is None:
                raise ctypes.WinError(error)

    def close(self) -> None:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel.CloseHandle.restype = ctypes.c_int
        for name in ("thread_handle", "handle"):
            value = getattr(self, name)
            if value:
                if not kernel.CloseHandle(ctypes.c_void_p(value)):
                    raise ctypes.WinError(ctypes.get_last_error())
                setattr(self, name, 0)


@dataclass
class _RunningChild:
    process: subprocess.Popen[bytes] | _WindowsProcess
    job: WindowsJobObject | None
    _cleanup_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    _closed: bool = False

    @property
    def pid(self) -> int:
        return self.process.pid

    def wait(self, timeout: float | None = None) -> int:
        return self.process.wait(timeout=timeout)

    def poll(self) -> int | None:
        return self.process.poll()

    def terminate_tree(self, timeout_seconds: float = 10.0) -> None:
        with self._cleanup_lock:
            if self._closed or (
                isinstance(self.process, _WindowsProcess)
                and self.process.handle == 0
                and (self.job is None or self.job.handle is None)
            ):
                return
            try:
                if self.job is not None:
                    self.job.terminate()
                else:
                    _terminate_posix_group(self.process, timeout_seconds)
                if self.job is not None:
                    self.job.wait_empty(timeout_seconds)
                try:
                    self.process.wait(timeout=timeout_seconds)
                except subprocess.TimeoutExpired:
                    self.process.terminate(1) if isinstance(self.process, _WindowsProcess) else self.process.kill()
                    try:
                        self.process.wait(timeout=timeout_seconds)
                    except subprocess.TimeoutExpired as exc:
                        raise RuntimeError(f"managed process {self.pid} did not terminate") from exc
            except BaseException:
                raise

    def close(self, timeout_seconds: float = 10.0) -> None:
        with self._cleanup_lock:
            if self._closed:
                return
            # A normally exiting parent can leave descendants. Closing its private
            # kill-on-close job is required on every completion path.
            error: BaseException | None = None
            try:
                if self.job is not None:
                    if self.job.active_processes() > 0:
                        self.job.terminate()
                        self.job.wait_empty(timeout_seconds)
                    self.job.close()
            except BaseException as exc:
                error = exc
                try:
                    if self.job is not None:
                        self.job.terminate()
                        self.job.close()
                except BaseException as termination_error:
                    error = RuntimeError("could not terminate or close child Job Object")
                    error.__cause__ = termination_error
            finally:
                if isinstance(self.process, _WindowsProcess):
                    try:
                        if self.process.poll() is None:
                            self.terminate_tree(timeout_seconds)
                    finally:
                        self.process.close()
                elif self.job is None:
                    _terminate_posix_group(self.process, timeout_seconds)
            if error is None or (
                isinstance(self.process, _WindowsProcess)
                and self.process.handle == 0
                and (self.job is None or self.job.handle is None)
            ):
                self._closed = True
            if error is not None:
                raise error


def _terminate_posix_group(process: subprocess.Popen[bytes], timeout_seconds: float) -> None:
    try:
        os.killpg(process.pid, 15)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        process.wait(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, 9)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            process.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"managed process group {process.pid} did not terminate") from exc


#: Whether to request atomic Job Object membership at process creation
#: (PROC_THREAD_ATTRIBUTE_JOB_LIST, Windows 10 1607+). Tests set it to False to exercise the fallback.
_JOB_LIST_SUPPORTED = True
_ERROR_NOT_SUPPORTED = 50
_ERROR_INVALID_PARAMETER = 87


def _assign_process_to_job(job_handle: int, process_handle: int) -> None:
    """Fallback membership for a suspended child when the atomic job list is unavailable."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel.AssignProcessToJobObject.restype = ctypes.c_int
    if not kernel.AssignProcessToJobObject(ctypes.c_void_p(job_handle), ctypes.c_void_p(process_handle)):
        raise ctypes.WinError(ctypes.get_last_error())


def _windows_create_suspended(
    executable: Path,
    args: list[str],
    cwd: Path,
    environment: Mapping[str, str],
    output_fd: int,
    job: WindowsJobObject,
) -> _WindowsProcess:
    """Create the child suspended and inside ``job``, then resume it.

    Membership is atomic where supported: the job is passed in the creation attributes, so the
    process never runs outside the job (if the job cannot be applied, creation itself fails and no
    process exists). Otherwise the suspended child is assigned explicitly; if that assignment fails,
    the exact child is terminated and waited for before the error propagates, so no child runs
    outside the job and none is orphaned.
    """
    class StartupInfo(ctypes.Structure):
        _fields_ = [
            ("cb", ctypes.c_uint32), ("lpReserved", ctypes.c_wchar_p),
            ("lpDesktop", ctypes.c_wchar_p), ("lpTitle", ctypes.c_wchar_p),
            ("dwX", ctypes.c_uint32), ("dwY", ctypes.c_uint32),
            ("dwXSize", ctypes.c_uint32), ("dwYSize", ctypes.c_uint32),
            ("dwXCountChars", ctypes.c_uint32), ("dwYCountChars", ctypes.c_uint32),
            ("dwFillAttribute", ctypes.c_uint32), ("dwFlags", ctypes.c_uint32),
            ("wShowWindow", ctypes.c_uint16), ("cbReserved2", ctypes.c_uint16),
            ("lpReserved2", ctypes.POINTER(ctypes.c_ubyte)),
            ("hStdInput", ctypes.c_void_p), ("hStdOutput", ctypes.c_void_p),
            ("hStdError", ctypes.c_void_p),
        ]

    class StartupInfoEx(ctypes.Structure):
        _fields_ = [("StartupInfo", StartupInfo), ("lpAttributeList", ctypes.c_void_p)]

    class ProcessInformation(ctypes.Structure):
        _fields_ = [
            ("hProcess", ctypes.c_void_p), ("hThread", ctypes.c_void_p),
            ("dwProcessId", ctypes.c_uint32), ("dwThreadId", ctypes.c_uint32),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.InitializeProcThreadAttributeList.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(ctypes.c_size_t)]
    kernel.InitializeProcThreadAttributeList.restype = ctypes.c_int
    kernel.UpdateProcThreadAttribute.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p]
    kernel.UpdateProcThreadAttribute.restype = ctypes.c_int
    kernel.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
    kernel.DeleteProcThreadAttributeList.restype = None
    kernel.CreateProcessW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_void_p]
    kernel.CreateProcessW.restype = ctypes.c_int
    kernel.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    kernel.TerminateProcess.restype = ctypes.c_int
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel.WaitForSingleObject.restype = ctypes.c_uint32
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel.CloseHandle.restype = ctypes.c_int

    assert msvcrt is not None
    output_handle = msvcrt.get_osfhandle(output_fd)
    attribute_size = ctypes.c_size_t()
    null_fd: int | None = None
    null_handle: int | None = None
    attribute_buffer = None
    attribute_list = None
    process_info = ProcessInformation()
    startup_ex = StartupInfoEx()
    startup_ex.StartupInfo.cb = ctypes.sizeof(StartupInfoEx)
    startup_ex.StartupInfo.dwFlags = 0x00000100  # STARTF_USESTDHANDLES
    initialized = False
    transferred = False
    try:
        os.set_handle_inheritable(output_handle, True)
        null_fd = os.open("NUL", os.O_RDONLY)
        null_handle = msvcrt.get_osfhandle(null_fd)
        os.set_handle_inheritable(null_handle, True)
        if kernel.InitializeProcThreadAttributeList(None, 2, 0, ctypes.byref(attribute_size)):
            raise RuntimeError("attribute-list sizing unexpectedly succeeded")
        attribute_buffer = ctypes.create_string_buffer(attribute_size.value)
        attribute_list = ctypes.cast(attribute_buffer, ctypes.c_void_p)
        startup_ex.StartupInfo.hStdInput = ctypes.c_void_p(null_handle)
        startup_ex.StartupInfo.hStdOutput = ctypes.c_void_p(output_handle)
        startup_ex.StartupInfo.hStdError = ctypes.c_void_p(output_handle)
        startup_ex.lpAttributeList = attribute_list
        handles = (ctypes.c_void_p * 2)(ctypes.c_void_p(null_handle), ctypes.c_void_p(output_handle))
        if not kernel.InitializeProcThreadAttributeList(attribute_list, 2, 0, ctypes.byref(attribute_size)):
            raise ctypes.WinError(ctypes.get_last_error())
        initialized = True
        if not kernel.UpdateProcThreadAttribute(
            attribute_list, 0, 0x00020002, handles, ctypes.sizeof(handles), None, None
        ):  # PROC_THREAD_ATTRIBUTE_HANDLE_LIST
            raise ctypes.WinError(ctypes.get_last_error())
        if job.handle is None:
            raise RuntimeError("child Job Object handle is unavailable")
        job_handles = (ctypes.c_void_p * 1)(ctypes.c_void_p(job.handle))
        use_job_list = _JOB_LIST_SUPPORTED
        if use_job_list and not kernel.UpdateProcThreadAttribute(
            attribute_list, 0, 0x0002000D, job_handles, ctypes.sizeof(job_handles), None, None
        ):  # PROC_THREAD_ATTRIBUTE_JOB_LIST, atomic at process creation
            error = ctypes.get_last_error()
            if error not in (_ERROR_NOT_SUPPORTED, _ERROR_INVALID_PARAMETER):
                raise ctypes.WinError(error)
            use_job_list = False
        environment_block = "\0".join(f"{key}={value}" for key, value in sorted(environment.items(), key=lambda pair: pair[0].upper())) + "\0\0"
        env_buffer = ctypes.create_unicode_buffer(environment_block)
        command_buffer = ctypes.create_unicode_buffer(subprocess.list2cmdline([str(executable), *args]))
        flags = 0x00000004 | 0x00000400 | 0x00080000 | 0x00000200  # SUSPENDED, UNICODE_ENV, EXTENDED_STARTUPINFO, NEW_PROCESS_GROUP
        if not kernel.CreateProcessW(
            str(executable), command_buffer, None, None, True, flags,
            ctypes.cast(env_buffer, ctypes.c_void_p), str(cwd), ctypes.byref(startup_ex), ctypes.byref(process_info),
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        process = _WindowsProcess(int(process_info.hProcess), int(process_info.hThread), int(process_info.dwProcessId))
        if not use_job_list:
            try:
                _assign_process_to_job(job.handle, process.handle)
            except BaseException:
                # The child never ran (still suspended): terminate and reap this exact process.
                kernel.TerminateProcess(ctypes.c_void_p(process.handle), 1)
                kernel.WaitForSingleObject(ctypes.c_void_p(process.handle), 10000)
                process.thread_handle = process.handle = 0
                raise
        try:
            process.resume()
        except BaseException:
            kernel.TerminateProcess(ctypes.c_void_p(process.handle), 1)
            kernel.WaitForSingleObject(ctypes.c_void_p(process.handle), 10000)
            process.thread_handle = process.handle = 0
            raise
        transferred = True
        return process
    finally:
        if initialized and attribute_list is not None:
            kernel.DeleteProcThreadAttributeList(attribute_list)
        if not transferred:
            if process_info.hThread:
                kernel.CloseHandle(process_info.hThread)
            if process_info.hProcess:
                kernel.CloseHandle(process_info.hProcess)
        if null_handle is not None:
            os.set_handle_inheritable(null_handle, False)
        os.set_handle_inheritable(output_handle, False)
        if null_fd is not None:
            os.close(null_fd)


def spawn_in_job(
    executable: Path,
    args: list[str],
    cwd: Path,
    environment: Mapping[str, str],
    output_fd: int,
    job: WindowsJobObject,
) -> _WindowsProcess:
    """Start a child inside an existing Job Object (Windows only); see :func:`_windows_create_suspended`."""
    if os.name != "nt":
        raise OSError("Job Object process creation is only available on Windows")
    return _windows_create_suspended(executable, args, cwd, environment, output_fd, job)


def _spawn_child(
    executable: Path,
    args: list[str],
    cwd: Path,
    environment: Mapping[str, str],
    output_fd: int,
) -> _RunningChild:
    if os.name == "nt":
        job = WindowsJobObject()
        try:
            process = _windows_create_suspended(executable, args, cwd, environment, output_fd, job)
        except BaseException:
            job.close()
            raise
        return _RunningChild(process, job)
    process = subprocess.Popen(
        [str(executable), *args], cwd=cwd, env=dict(environment), stdin=subprocess.DEVNULL,
        stdout=output_fd, stderr=subprocess.STDOUT, shell=False, close_fds=True,
        start_new_session=True,
    )
    return _RunningChild(process, None)


class ProcessSupervisor:
    def __init__(self) -> None:
        self._children: dict[int, _RunningChild] = {}
        self._run_tasks: dict[int, asyncio.Task[object]] = {}
        self._workspace_roots: dict[int, Path] = {}
        self._blocked_workspace_roots: set[Path] = set()
        self._archived_workspace_roots: set[Path] = set()
        self._workspace_cleanup_failures: dict[int, Path] = {}
        self._state_lock = asyncio.Lock()
        self._closed = False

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
        child_env = child_environment() if environment is None else child_environment(environment)
        resolved_workspace = workspace_root.resolve(strict=True)
        _reject_archived_workspace(resolved_workspace)
        resolved_log = log_path.resolve(strict=False)
        if resolved_log != resolved_workspace and resolved_workspace not in resolved_log.parents:
            raise ValueError("child log path must remain inside its assigned workspace")
        start = time.monotonic()
        async with self._state_lock:
            if self._closed:
                raise RuntimeError("process supervisor is closed")
            if any(_paths_overlap(resolved_workspace, blocked) for blocked in self._blocked_workspace_roots | self._archived_workspace_roots):
                raise RuntimeError("workspace is being cleaned or archived")
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("ab") as output:
                spawn_task = asyncio.create_task(
                    asyncio.to_thread(_spawn_child, exe, argv, workdir, child_env, output.fileno())
                )
                child, cancelled_during_spawn = await _collect_spawn_result(spawn_task)
                self._children[child.pid] = child
                self._workspace_roots[child.pid] = resolved_workspace
                current_task = asyncio.current_task()
                assert current_task is not None
                self._run_tasks[child.pid] = current_task  # type: ignore[assignment]
        if cancelled_during_spawn:
            termination_error: BaseException | None = None
            try:
                await _await_owned_task(asyncio.create_task(asyncio.to_thread(child.terminate_tree)))
            except BaseException as exc:
                termination_error = exc
            close_error: BaseException | None = None
            try:
                await _await_owned_task(asyncio.create_task(asyncio.to_thread(child.close)))
            except BaseException as exc:
                close_error = exc
            async with self._state_lock:
                if close_error is not None:
                    self._workspace_cleanup_failures[child.pid] = resolved_workspace
                self._children.pop(child.pid, None)
                self._run_tasks.pop(child.pid, None)
                self._workspace_roots.pop(child.pid, None)
            if close_error is not None or termination_error is not None:
                raise asyncio.CancelledError from (close_error or termination_error)
            raise asyncio.CancelledError
        wait_task = asyncio.create_task(asyncio.to_thread(child.wait))
        try:
            try:
                done, _ = await asyncio.wait({wait_task}, timeout=timeout_seconds)
                if not done:
                    await asyncio.to_thread(child.terminate_tree)
                    await wait_task
                    raise SubprocessTimeout(exe, timeout_seconds, log_path)
                returncode = wait_task.result()
            except asyncio.CancelledError:
                cleanup = asyncio.create_task(asyncio.to_thread(child.terminate_tree))
                await _await_owned_task(cleanup)
                await _await_owned_task(wait_task)
                raise
            finally:
                try:
                    if not wait_task.done():
                        await _await_owned_task(asyncio.create_task(asyncio.to_thread(child.terminate_tree)))
                        await _await_owned_task(wait_task)
                finally:
                    try:
                        await _await_owned_task(asyncio.create_task(asyncio.to_thread(child.close)))
                    except BaseException:
                        async with self._state_lock:
                            self._workspace_cleanup_failures[child.pid] = resolved_workspace
                        raise
        finally:
            async with self._state_lock:
                self._children.pop(child.pid, None)
                self._run_tasks.pop(child.pid, None)
                self._workspace_roots.pop(child.pid, None)
        result = ProcessResult(child.pid, returncode, time.monotonic() - start, log_path)
        if check and returncode != 0:
            raise SubprocessFailure(exe, returncode, log_path)
        return result
    async def close(self) -> None:
        async with self._state_lock:
            self._closed = True
            children = list(self._children.values())
            run_tasks = list(self._run_tasks.values())
        errors: list[BaseException] = []
        for child in children:
            try:
                await asyncio.to_thread(child.terminate_tree)
            except BaseException as exc:
                errors.append(exc)
        current = asyncio.current_task()
        results = await asyncio.gather(
            *(task for task in run_tasks if task is not current), return_exceptions=True
        )
        errors.extend(
            result for result in results
            if isinstance(result, BaseException)
            and not isinstance(result, (SubprocessFailure, asyncio.CancelledError))
        )
        if errors:
            raise RuntimeError(f"cleanup failed for {len(errors)} managed child operation(s)") from errors[0]

    @asynccontextmanager
    async def workspace_cleanup_guard(self, workspace_root: Path) -> AsyncIterator[None]:
        """Prevent new managed processes and require existing ones to be gone."""
        root = workspace_root.resolve(strict=True)
        async with self._state_lock:
            if any(_paths_overlap(root, active) for active in self._workspace_roots.values()):
                raise RuntimeError("workspace cleanup refused while a managed child is active")
            if any(_paths_overlap(root, failed) for failed in self._workspace_cleanup_failures.values()):
                raise RuntimeError("workspace cleanup refused because prior child termination was not verified")
            if any(_paths_overlap(root, blocked) for blocked in self._blocked_workspace_roots):
                raise RuntimeError("workspace is already being cleaned or archived")
            if any(_paths_overlap(root, archived) for archived in self._archived_workspace_roots):
                raise RuntimeError("archived workspace cannot be cleaned or reused")
            self._blocked_workspace_roots.add(root)
        try:
            yield
        finally:
            async with self._state_lock:
                self._blocked_workspace_roots.discard(root)

    async def mark_workspace_archived(self, workspace_root: Path) -> None:
        root = workspace_root.resolve(strict=True)
        async with self._state_lock:
            if any(_paths_overlap(root, active) for active in self._workspace_roots.values()):
                raise RuntimeError("workspace cannot be archived while a managed child is active")
            self._archived_workspace_roots.add(root)


async def _collect_spawn_result(spawn_task: asyncio.Task[_RunningChild]) -> tuple[_RunningChild, bool]:
    """Keep a threaded launch owned until its child/Job handles are collected."""
    cancellation_requested = False
    current = asyncio.current_task()
    while True:
        try:
            return await asyncio.shield(spawn_task), cancellation_requested
        except asyncio.CancelledError:
            if spawn_task.cancelled():
                raise
            cancellation_requested = True
            if current is not None:
                while current.cancelling():
                    current.uncancel()
        except BaseException as exc:
            if cancellation_requested:
                raise asyncio.CancelledError from exc
            raise


_T = TypeVar("_T")


async def _await_owned_task(task: asyncio.Task[_T]) -> tuple[_T, bool]:
    """Await a child-owned operation through repeated cancellation requests."""
    cancellation_requested = False
    current = asyncio.current_task()
    while True:
        try:
            return await asyncio.shield(task), cancellation_requested
        except asyncio.CancelledError:
            if task.cancelled():
                raise
            cancellation_requested = True
            if current is not None:
                while current.cancelling():
                    current.uncancel()
