"""Windows host validation and a machine-readable qualification report."""

from __future__ import annotations

import ctypes
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

from src.config.settings import DEFAULT_DATA_ROOT, FORMAT_NAMES, ProfileLimits, RuntimeSettings


class HostQualificationError(RuntimeError):
    def __init__(self, report: "QualificationReport") -> None:
        self.report = report
        failed = [f"{check.name}: {check.detail}" for check in report.checks if check.required and not check.passed]
        super().__init__("Host qualification failed: " + ", ".join(failed))


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool
    required: bool
    detail: str


@dataclass(frozen=True)
class QualificationReport:
    checked_at_utc: str
    platform: str
    data_root: str
    global_ready: bool
    checks: tuple[CheckResult, ...]
    profiles: dict[str, dict[str, object]]
    host_facts: dict[str, object] = field(default_factory=dict)
    configured_limits: dict[str, object] = field(default_factory=dict)

    def as_dict(self) -> dict[str, object]:
        return {
            "checked_at_utc": self.checked_at_utc,
            "platform": self.platform,
            "data_root": self.data_root,
            "global_ready": self.global_ready,
            "checks": [asdict(check) for check in self.checks],
            "profiles": self.profiles,
            "host_facts": self.host_facts,
            "configured_limits": self.configured_limits,
        }


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def validate_data_root(
    path_value: Path,
    repository_root: Path,
    environ: dict[str, str] | None = None,
    *,
    volume_check: Callable[[Path], tuple[bool, str]] | None = None,
) -> Path:
    """Reject network, repo, OneDrive, and non-absolute runtime paths."""
    env = os.environ if environ is None else environ
    raw = os.path.expandvars(str(path_value))
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise ValueError("DATA_ROOT must be an absolute local path")
    if str(path).startswith(("\\\\", "//")):
        raise ValueError("DATA_ROOT cannot be a UNC or network path")
    resolved = path.resolve(strict=False)
    if str(resolved).startswith(("\\\\", "//")):
        raise ValueError("DATA_ROOT resolves to a UNC or network path")
    repo = repository_root.resolve(strict=True)
    if _is_relative_to(resolved, repo):
        raise ValueError("DATA_ROOT cannot be inside the repository")
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        value = env.get(name)
        if value:
            one_drive = Path(os.path.expandvars(value)).expanduser()
            try:
                one_drive_resolved = one_drive.resolve(strict=False)
            except OSError:
                continue
            if _is_relative_to(resolved, one_drive_resolved):
                raise ValueError(f"DATA_ROOT cannot be inside {name}")
    check_volume = volume_check or (_windows_volume_info if os.name == "nt" else None)
    if check_volume is not None:
        permitted, detail = check_volume(resolved)
        if not permitted:
            raise ValueError(f"DATA_ROOT volume is not permitted: {detail}")
    return resolved


def _windows_volume_info(path: Path) -> tuple[bool, str]:
    if os.name != "nt":
        return False, "Windows volume checks require Windows"
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetVolumePathNameW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32]
    kernel.GetVolumePathNameW.restype = ctypes.c_int
    volume_root = ctypes.create_unicode_buffer(32768)
    if not kernel.GetVolumePathNameW(str(path), volume_root, len(volume_root)):
        return False, f"GetVolumePathNameW failed with WinError {ctypes.get_last_error()}"
    root = volume_root.value
    if root.startswith("\\\\"):
        return False, "DATA_ROOT resolves to a network volume"
    kernel.GetDriveTypeW.argtypes = [ctypes.c_wchar_p]
    kernel.GetDriveTypeW.restype = ctypes.c_uint32
    drive_type = kernel.GetDriveTypeW(root)
    if drive_type != 3:  # DRIVE_FIXED
        return False, f"DATA_ROOT drive is not a fixed local disk (GetDriveType={drive_type})"
    filesystem = ctypes.create_unicode_buffer(64)
    kernel.GetVolumeInformationW.argtypes = [
        ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_wchar_p, ctypes.c_uint32,
    ]
    kernel.GetVolumeInformationW.restype = ctypes.c_int
    ok = kernel.GetVolumeInformationW(
        root, None, 0, None, None, None, filesystem, len(filesystem)
    )
    if not ok:
        return False, f"GetVolumeInformationW failed with WinError {ctypes.get_last_error()}"
    if filesystem.value.upper() != "NTFS":
        return False, f"DATA_ROOT requires NTFS, found {filesystem.value or 'unknown'}"
    return True, f"local NTFS volume {root}"


def _check_placeholder_tree(root: Path) -> tuple[bool, str]:
    if not root.is_dir():
        return False, f"skills directory is unavailable: {root}"
    if os.name != "nt":
        return True, "skills directory is local and readable (Windows placeholder check not available)"
    offline = 0x00001000
    recall_on_data_access = 0x00400000
    candidates: Iterable[Path] = [root, *root.rglob("*")]
    for item in candidates:
        attributes = ctypes.windll.kernel32.GetFileAttributesW(str(item))
        if attributes == 0xFFFFFFFF:
            return False, f"could not inspect skills path: {item}"
        if attributes & (offline | recall_on_data_access):
            return False, f"OneDrive/cloud placeholder is not hydrated: {item}"
        if item.is_file():
            try:
                with item.open("rb") as handle:
                    handle.read(1)
            except OSError as exc:
                return False, f"skills file is not readable: {item} ({exc.__class__.__name__})"
    return True, "skills directory is locally available and contains no offline placeholders"


def _resolve_tool(override: Path | None, name: str) -> Path | None:
    if override is not None:
        candidate = override.expanduser()
        return candidate.resolve() if candidate.is_file() else None
    found = shutil.which(name)
    return Path(found).resolve() if found else None


def _tool_probe(executable: Path, args: list[str], timeout: float = 10.0) -> tuple[int, str]:
    """Small synchronous probe routed through the shared safe launch rules."""
    if executable.suffix.lower() in {".cmd", ".bat"} or not executable.is_absolute():
        raise ValueError("tool path must be an absolute executable, not a command shim")
    completed = subprocess.run(
        [str(executable), *args],
        shell=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=timeout,
        check=False,
        env={
            key: value
            for key, value in os.environ.items()
            if key.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATHEXT"}
        },
    )
    return completed.returncode, completed.stdout.decode("utf-8", errors="replace")


def _host_memory_bytes() -> int | None:
    if os.name == "nt":
        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_uint32), ("dwMemoryLoad", ctypes.c_uint32),
                ("ullTotalPhys", ctypes.c_uint64), ("ullAvailPhys", ctypes.c_uint64),
                ("ullTotalPageFile", ctypes.c_uint64), ("ullAvailPageFile", ctypes.c_uint64),
                ("ullTotalVirtual", ctypes.c_uint64), ("ullAvailVirtual", ctypes.c_uint64),
                ("ullAvailExtendedVirtual", ctypes.c_uint64),
            ]

        status = MemoryStatus()
        status.dwLength = ctypes.sizeof(status)
        function = ctypes.WinDLL("kernel32", use_last_error=True).GlobalMemoryStatusEx
        function.argtypes = [ctypes.POINTER(MemoryStatus)]
        function.restype = ctypes.c_int
        if function(ctypes.byref(status)):
            return int(status.ullTotalPhys)
        return None
    try:
        return int(os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE"))
    except (AttributeError, OSError, ValueError):
        return None


def _hardware_inventory() -> dict[str, object]:
    if os.name != "nt":
        return {}
    powershell = Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if not powershell.is_file():
        return {}
    command = (
        "$cpu=Get-CimInstance Win32_Processor | Select-Object -First 1 Name,NumberOfCores,NumberOfLogicalProcessors; "
        "$gpus=@(Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name); "
        "[pscustomobject]@{cpu_model=$cpu.Name; physical_cores=$cpu.NumberOfCores; "
        "logical_processors=$cpu.NumberOfLogicalProcessors; gpus=$gpus} | ConvertTo-Json -Compress"
    )
    try:
        completed = subprocess.run(
            [str(powershell), "-NoProfile", "-NonInteractive", "-Command", command],
            shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=10, check=False, env={key: value for key, value in os.environ.items()
                                           if key.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP"}},
        )
        if completed.returncode != 0:
            return {}
        inventory = json.loads(completed.stdout.decode("utf-8", "replace"))
        if isinstance(inventory.get("gpus"), str):
            inventory["gpus"] = [inventory["gpus"]]
        return inventory
    except (OSError, subprocess.SubprocessError):
        return {}
    except (json.JSONDecodeError, AttributeError, TypeError):
        return {}


def collect_host_facts(
    data_root: Path = DEFAULT_DATA_ROOT,
    repository_root: Path | None = None,
    ffmpeg_override: Path | None = None,
    ffprobe_override: Path | None = None,
) -> dict[str, object]:
    """Read host inventory without creating DATA_ROOT or other runtime files."""
    hardware = _hardware_inventory()
    facts: dict[str, object] = {
        "python_version": platform.python_version(),
        "python_executable": sys.executable,
        "python_supported": (3, 11) <= sys.version_info[:2] < (3, 14),
        "cpu": hardware.get("cpu_model") or platform.processor() or platform.machine(),
        "physical_cores": hardware.get("physical_cores"),
        "logical_processors": hardware.get("logical_processors") or os.cpu_count(),
        "total_physical_memory_bytes": _host_memory_bytes(),
        "gpu_inventory": hardware.get("gpus", []),
    }
    repo = repository_root or Path(__file__).resolve().parents[2]
    try:
        resolved = validate_data_root(data_root, repo)
        facts["data_root_resolved"] = str(resolved)
        if os.name == "nt":
            allowed, volume = _windows_volume_info(resolved)
        else:
            allowed, volume = True, "volume not checked outside Windows"
        facts["data_root_filesystem"] = volume
        if allowed:
            sample = resolved
            while not sample.exists() and sample != sample.parent:
                sample = sample.parent
            usage = shutil.disk_usage(sample)
            facts["data_root_disk"] = {
                "sample_path": str(sample), "total_bytes": usage.total,
                "used_bytes": usage.used, "free_bytes": usage.free,
            }
        else:
            facts["data_root_disk"] = None
    except (OSError, ValueError) as exc:
        facts["data_root_error"] = str(exc)
        facts["data_root_disk"] = None
    facts["ffmpeg_exe"] = str(_resolve_tool(ffmpeg_override, "ffmpeg.exe" if os.name == "nt" else "ffmpeg") or "") or None
    facts["ffprobe_exe"] = str(_resolve_tool(ffprobe_override, "ffprobe.exe" if os.name == "nt" else "ffprobe") or "") or None
    return facts


def qualify_host(
    settings: RuntimeSettings,
    repository_root: Path,
    skills_root: Path,
    *,
    tool_probe: Callable[[Path, list[str]], tuple[int, str]] = _tool_probe,
    require_windows: bool = True,
    resolved_data_root: Path | None = None,
) -> QualificationReport:
    checks: list[CheckResult] = []
    resolved_root: Path
    try:
        resolved_root = resolved_data_root if resolved_data_root is not None else validate_data_root(settings.data_root, repository_root)
        if not resolved_root.is_absolute():
            raise ValueError("DATA_ROOT must be an absolute resolved path")
        checks.append(CheckResult("data_root_location", True, True, str(resolved_root)))
    except (ValueError, OSError) as exc:
        checks.append(CheckResult("data_root_location", False, True, str(exc)))
        resolved_root = settings.data_root

    is_windows = os.name == "nt"
    checks.append(CheckResult("windows_host", is_windows or not require_windows, True, platform.platform()))
    runtime_supported = (3, 11) <= sys.version_info[:2] < (3, 14)
    checks.append(CheckResult(
        "python_runtime", runtime_supported, True,
        f"version={platform.python_version()}; executable={sys.executable}; supported=>=3.11,<3.14 (development pin 3.13)",
    ))
    if not checks[0].passed:
        volume_ok, volume_detail = False, "not checked because DATA_ROOT location is invalid"
    elif is_windows:
        volume_ok, volume_detail = _windows_volume_info(resolved_root)
    else:
        volume_ok, volume_detail = (not require_windows, "not checked outside Windows")
    checks.append(CheckResult("local_ntfs_volume", volume_ok, True, volume_detail))

    if checks[0].passed and volume_ok:
        try:
            resolved_root.mkdir(parents=True, exist_ok=True)
            (resolved_root / "run").mkdir(exist_ok=True)
            available = shutil.disk_usage(resolved_root).free
            checks.append(
                CheckResult(
                    "free_space_floor",
                    available >= settings.min_free_space_bytes,
                    True,
                    f"available={available}; required={settings.min_free_space_bytes} bytes",
                )
            )
            with tempfile.NamedTemporaryFile(prefix=".codex-write-check-", dir=resolved_root / "run", delete=True):
                pass
            checks.append(CheckResult("data_root_write_access", True, True, "create/delete probe succeeded"))
        except OSError as exc:
            checks.append(CheckResult("data_root_write_access", False, True, f"{exc.__class__.__name__}: {exc}"))
    else:
        checks.extend(
            [
                CheckResult("free_space_floor", False, True, "not checked because DATA_ROOT volume is invalid"),
                CheckResult("data_root_write_access", False, True, "not checked because DATA_ROOT volume is invalid"),
            ]
        )

    skills_ok, skills_detail = _check_placeholder_tree(skills_root)
    checks.append(CheckResult("skills_local_and_readable", skills_ok, True, skills_detail))

    ffmpeg = _resolve_tool(settings.ffmpeg_exe, "ffmpeg.exe" if is_windows else "ffmpeg")
    ffprobe = _resolve_tool(settings.ffprobe_exe, "ffprobe.exe" if is_windows else "ffprobe")
    if ffmpeg is None:
        checks.append(CheckResult("ffmpeg_available", False, True, "ffmpeg executable is not configured or on PATH"))
    else:
        try:
            code, version = tool_probe(ffmpeg, ["-hide_banner", "-version"])
            checks.append(CheckResult("ffmpeg_available", code == 0, True, version.splitlines()[0] if version else f"exit {code}"))
            code, build = tool_probe(ffmpeg, ["-hide_banner", "-buildconf"])
            has_libass = code == 0 and "--enable-libass" in build
            checks.append(CheckResult("ffmpeg_libass", has_libass, True, "libass enabled" if has_libass else "FFmpeg build lacks --enable-libass"))
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            checks.append(CheckResult("ffmpeg_available", False, True, f"probe failed: {exc.__class__.__name__}"))
            checks.append(CheckResult("ffmpeg_libass", False, True, "not checked because FFmpeg probe failed"))
    if ffprobe is None:
        checks.append(CheckResult("ffprobe_available", False, True, "ffprobe executable is not configured or on PATH"))
    else:
        try:
            code, version = tool_probe(ffprobe, ["-hide_banner", "-version"])
            checks.append(CheckResult("ffprobe_available", code == 0, True, version.splitlines()[0] if version else f"exit {code}"))
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            checks.append(CheckResult("ffprobe_available", False, True, f"probe failed: {exc.__class__.__name__}"))

    fonts_dir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    required_font = fonts_dir / "segoeui.ttf"
    checks.append(CheckResult("subtitle_font", required_font.is_file(), True, str(required_font)))
    checks.append(CheckResult(
        "tts_prerequisites", False, False,
        "provider and runtime prerequisites are not selected or qualified",
    ))
    checks.append(CheckResult(
        "stt_prerequisites", False, False,
        "provider/model and runtime prerequisites are not selected or qualified",
    ))

    root_usage = None
    try:
        if not (checks[0].passed and volume_ok):
            raise OSError("unqualified DATA_ROOT volume")
        probe_path = resolved_root if resolved_root.exists() else resolved_root.parent
        usage = shutil.disk_usage(probe_path)
        root_usage = {"total_bytes": usage.total, "used_bytes": usage.used, "free_bytes": usage.free}
    except OSError:
        pass

    profiles: dict[str, dict[str, object]] = {}
    for name in FORMAT_NAMES:
        limits: ProfileLimits = settings.profile_limits(name)
        profiles[name] = {
            "dispatch_enabled": limits.enabled and all(check.passed for check in checks if check.required),
            "configuration_valid": limits.enabled,
            "timeout_seconds": str(limits.timeout_seconds) if limits.timeout_seconds is not None else None,
            "disk_reservation_bytes": limits.disk_reservation_bytes,
            "reason": limits.reason,
        }

    global_ready = all(check.passed for check in checks if check.required)
    hardware = _hardware_inventory()
    return QualificationReport(
        checked_at_utc=datetime.now(timezone.utc).isoformat(),
        platform=platform.platform(),
        data_root=str(resolved_root),
        global_ready=global_ready,
        checks=tuple(checks),
        profiles=profiles,
        host_facts={
            "python_version": platform.python_version(),
            "python_executable": sys.executable,
            "cpu": hardware.get("cpu_model") or platform.processor() or platform.machine(),
            "physical_cores": hardware.get("physical_cores"),
            "logical_processors": hardware.get("logical_processors") or os.cpu_count(),
            "total_physical_memory_bytes": _host_memory_bytes(),
            "gpu_inventory": hardware.get("gpus", []),
            "data_root_resolved": str(resolved_root),
            "data_root_filesystem": volume_detail,
            "data_root_disk": root_usage,
            "ffmpeg_exe": str(ffmpeg) if ffmpeg else None,
            "ffprobe_exe": str(ffprobe) if ffprobe else None,
        },
        configured_limits={
            "min_free_space_bytes": settings.min_free_space_bytes,
            "max_recovery_attempts": settings.max_recovery_attempts,
            "worker_concurrency": settings.worker_concurrency,
            "heavy_media_concurrency": settings.heavy_media_concurrency,
            "profiles": {
                name: {
                    "valid": settings.profile_limits(name).enabled,
                    "timeout_seconds": str(settings.profile_limits(name).timeout_seconds) if settings.profile_limits(name).timeout_seconds is not None else None,
                    "disk_reservation_bytes": settings.profile_limits(name).disk_reservation_bytes,
                    "reason": settings.profile_limits(name).reason,
                }
                for name in FORMAT_NAMES
            },
        },
    )


def require_qualified_host(report: QualificationReport) -> None:
    if not report.global_ready:
        raise HostQualificationError(report)


def write_report(report: QualificationReport, output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report.as_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
