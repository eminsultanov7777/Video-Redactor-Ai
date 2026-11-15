"""Windows host validation and a machine-readable qualification report."""

from __future__ import annotations

import ctypes
import json
import os
import platform
import shutil
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

from src.config.settings import FORMAT_NAMES, ProfileLimits, RuntimeSettings


class HostQualificationError(RuntimeError):
    def __init__(self, report: "QualificationReport") -> None:
        self.report = report
        failed = [check.name for check in report.checks if check.required and not check.passed]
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

    def as_dict(self) -> dict[str, object]:
        return {
            "checked_at_utc": self.checked_at_utc,
            "platform": self.platform,
            "data_root": self.data_root,
            "global_ready": self.global_ready,
            "checks": [asdict(check) for check in self.checks],
            "profiles": self.profiles,
        }


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _resolve_existing_parent(path: Path) -> Path:
    candidate = path
    missing: list[str] = []
    while not candidate.exists() and candidate != candidate.parent:
        missing.append(candidate.name)
        candidate = candidate.parent
    resolved = candidate.resolve(strict=True)
    for part in reversed(missing):
        resolved = resolved / part
    return resolved


def validate_data_root(path_value: Path, repository_root: Path, environ: dict[str, str] | None = None) -> Path:
    """Reject network, repo, OneDrive, and non-absolute runtime paths."""
    env = os.environ if environ is None else environ
    raw = os.path.expandvars(str(path_value))
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise ValueError("DATA_ROOT must be an absolute local path")
    if str(path).startswith(("\\\\", "//")):
        raise ValueError("DATA_ROOT cannot be a UNC or network path")
    resolved = _resolve_existing_parent(path)
    repo = repository_root.resolve(strict=True)
    if _is_relative_to(resolved, repo):
        raise ValueError("DATA_ROOT cannot be inside the repository")
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        value = env.get(name)
        if value:
            one_drive = Path(os.path.expandvars(value)).expanduser()
            try:
                one_drive_resolved = _resolve_existing_parent(one_drive)
            except OSError:
                continue
            if _is_relative_to(resolved, one_drive_resolved):
                raise ValueError(f"DATA_ROOT cannot be inside {name}")
    return path


def _windows_volume_info(path: Path) -> tuple[bool, str]:
    if os.name != "nt":
        return False, "Windows volume checks require Windows"
    drive = path.drive
    if not drive:
        return False, "DATA_ROOT must be on a local drive"
    drive_type = ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(drive + "\\"))
    if drive_type != 3:  # DRIVE_FIXED
        return False, f"DATA_ROOT drive is not a fixed local disk (GetDriveType={drive_type})"
    filesystem = ctypes.create_unicode_buffer(64)
    ok = ctypes.windll.kernel32.GetVolumeInformationW(
        ctypes.c_wchar_p(drive + "\\"), None, 0, None, None, None, filesystem, len(filesystem)
    )
    if not ok:
        return False, f"GetVolumeInformationW failed with WinError {ctypes.get_last_error()}"
    if filesystem.value.upper() != "NTFS":
        return False, f"DATA_ROOT requires NTFS, found {filesystem.value or 'unknown'}"
    return True, f"local NTFS volume {drive}"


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


def qualify_host(
    settings: RuntimeSettings,
    repository_root: Path,
    skills_root: Path,
    *,
    tool_probe: Callable[[Path, list[str]], tuple[int, str]] = _tool_probe,
    require_windows: bool = True,
) -> QualificationReport:
    checks: list[CheckResult] = []
    resolved_root: Path
    try:
        resolved_root = validate_data_root(settings.data_root, repository_root)
        checks.append(CheckResult("data_root_location", True, True, str(resolved_root)))
    except (ValueError, OSError) as exc:
        checks.append(CheckResult("data_root_location", False, True, str(exc)))
        resolved_root = settings.data_root

    is_windows = os.name == "nt"
    checks.append(CheckResult("windows_host", is_windows or not require_windows, True, platform.platform()))
    if is_windows and resolved_root.is_absolute():
        volume_ok, volume_detail = _windows_volume_info(resolved_root)
    else:
        volume_ok, volume_detail = (not require_windows, "not checked outside Windows")
    checks.append(CheckResult("local_ntfs_volume", volume_ok, True, volume_detail))

    if checks[0].passed:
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
                CheckResult("free_space_floor", False, True, "not checked because DATA_ROOT is invalid"),
                CheckResult("data_root_write_access", False, True, "not checked because DATA_ROOT is invalid"),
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
    return QualificationReport(
        checked_at_utc=datetime.now(timezone.utc).isoformat(),
        platform=platform.platform(),
        data_root=str(resolved_root),
        global_ready=global_ready,
        checks=tuple(checks),
        profiles=profiles,
    )


def require_qualified_host(report: QualificationReport) -> None:
    if not report.global_ready:
        raise HostQualificationError(report)


def write_report(report: QualificationReport, output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report.as_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
