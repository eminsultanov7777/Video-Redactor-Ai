"""Scoped job workspaces, read-only shared assets, and allowlisted cleanup."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
import stat
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from typing import BinaryIO, Callable

from filelock import FileLock, Timeout

from src.runtime.atomic import AtomicReplaceError, atomic_promote_file, atomic_write_bytes, atomic_write_json, staged_path
from src.runtime.process import ProcessSupervisor


JOB_ID_RE = re.compile(r"^job_\d{8}_\d{3,}$")
SAFE_COMPONENT_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
TEMP_FILE_RE = re.compile(r"^.+\.tmp-[0-9a-fA-F]{8,}(?:\.[A-Za-z0-9]{1,16})?$")
RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
PROTECTED_DIRS = {"checkpoints", "superseded"}
WORKSPACE_DIRS = ("inputs", "logs", "frames", "render_public", "superseded", "checkpoints", "deliverables")
DELIVERABLE_DIRS = ("inputs", "logs", "frames", "render_public", "superseded", "checkpoints")
REQUIRED_WORKSPACE_DIRS = ("inputs", "logs", "superseded", "checkpoints", "deliverables")
REQUIRED_DELIVERABLE_DIRS = ("inputs", "logs", "superseded", "checkpoints")
TERMINAL_STATES = {"PUBLISHED", "REJECTED", "FAILED", "CANCELLED"}


class SecurityException(ValueError):
    """Raised when an untrusted identifier or path escapes its assigned scope."""


class WorkspaceError(RuntimeError):
    pass


class IncompleteWorkspaceError(WorkspaceError):
    pass


class CorruptWorkspaceError(WorkspaceError):
    pass


def validate_job_id(job_id: str) -> str:
    if not isinstance(job_id, str) or not JOB_ID_RE.fullmatch(job_id):
        raise SecurityException("job_id must match job_YYYYMMDD_NNN")
    return job_id


def validate_component(value: str) -> str:
    if not isinstance(value, str) or not SAFE_COMPONENT_RE.fullmatch(value):
        raise SecurityException("path component contains unsupported characters or length")
    if value.endswith((".", " ")) or value.split(".", 1)[0].rstrip(" .").upper() in RESERVED_NAMES:
        raise SecurityException("path component is a reserved Windows name")
    if ":" in value:
        raise SecurityException("alternate data streams and drive-relative paths are forbidden")
    return value


def _is_reparse(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    return bool(getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _assert_no_reparse(path: Path, boundary: Path) -> None:
    boundary = boundary.resolve(strict=False)
    candidate = path.absolute()
    try:
        relative = candidate.relative_to(boundary)
    except ValueError as exc:
        raise SecurityException("path escapes its owned filesystem boundary") from exc
    current = boundary
    if _is_reparse(current):
        raise SecurityException("owned filesystem boundary is a symlink or junction")
    for part in relative.parts:
        current = current / part
        if _is_reparse(current):
            raise SecurityException(f"refusing to follow symlink or junction: {current}")


def _contained(base: Path, relative: str | os.PathLike[str]) -> Path:
    raw = os.fspath(relative)
    windows = PureWindowsPath(raw)
    if not raw or windows.is_absolute() or windows.drive or windows.root:
        raise SecurityException("artifact path must be relative")
    normalized = raw.replace("\\", "/")
    parts = normalized.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise SecurityException("artifact path contains an unsafe component")
    for part in parts:
        validate_component(part)
    if any(part.lower() in {".workspace.json", ".deliverable.json", ".archive.json"} for part in parts):
        raise SecurityException("workspace control files are not artifact paths")
    candidate = base.joinpath(*parts)
    root_resolved = base.resolve(strict=False)
    resolved = candidate.resolve(strict=False)
    if os.path.normcase(str(resolved)) != os.path.normcase(str(root_resolved)) and root_resolved not in resolved.parents:
        raise SecurityException("artifact path escapes its workspace")
    _assert_no_reparse(candidate, root_resolved)
    return candidate


def _manifest_path(root: Path, name: str = ".workspace.json") -> Path:
    return root / name


def _load_json_object(path: Path) -> dict[str, object]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise IncompleteWorkspaceError(f"workspace control file is missing: {path.name}") from exc
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise CorruptWorkspaceError(f"workspace control file is unreadable or corrupt: {path.name}") from exc
    if not isinstance(value, dict):
        raise CorruptWorkspaceError(f"workspace control file is not an object: {path.name}")
    return value


@dataclass(frozen=True)
class Workspace:
    manager: "WorkspaceManager"
    job_id: str
    root: Path
    job_root: Path
    deliverable_id: str | None = None

    def _manifest(self) -> dict[str, object]:
        _assert_no_reparse(self.root, self.manager.workspaces_root)
        marker_name = ".workspace.json" if self.deliverable_id is None else ".deliverable.json"
        marker_path = _manifest_path(self.root, marker_name)
        _assert_no_reparse(marker_path, self.root)
        value = _load_json_object(marker_path)
        if value.get("job_id") != self.job_id or value.get("owner_token") != self.manager._owner_token(self.job_id):
            raise CorruptWorkspaceError("workspace ownership manifest does not match its job")
        if value.get("schema_version") != 1 or value.get("lifecycle") not in {"ACTIVE", "ARCHIVED"}:
            raise CorruptWorkspaceError("workspace lifecycle manifest is invalid")
        # frames/ and render_public/ are disposable transient directories and
        # may be absent after canonical cleanup; durable layout remains required.
        required_dirs = REQUIRED_WORKSPACE_DIRS if self.deliverable_id is None else REQUIRED_DELIVERABLE_DIRS
        for name in required_dirs:
            required = self.root / name
            _assert_no_reparse(required, self.root)
            if not required.is_dir():
                raise IncompleteWorkspaceError(f"workspace directory is missing: {required.name}")
        return value

    def _is_archived(self) -> bool:
        if self._manifest().get("lifecycle") == "ARCHIVED":
            return True
        if self.deliverable_id is not None:
            return self.manager._job_manifest(self.job_id).get("lifecycle") == "ARCHIVED"
        return False

    def artifact_path(self, relative: str | os.PathLike[str], *, create_parents: bool = False) -> Path:
        self._manifest()
        target = _contained(self.root, relative)
        if create_parents:
            parent = target.parent
            _assert_no_reparse(parent, self.root)
            parent.mkdir(parents=True, exist_ok=True)
            _assert_no_reparse(parent, self.root)
        return target

    def write_bytes(
        self,
        relative: str | os.PathLike[str],
        data: bytes,
        *,
        validator: Callable[[Path], None] | None = None,
        replace_attempts: int = 8,
    ) -> Path:
        with self.manager._job_lock(self.job_id):
            if self._is_archived():
                raise WorkspaceError("archived workspace is read-only")
            target = self.artifact_path(relative, create_parents=True)
            expected_hash = hashlib.sha256(data).hexdigest()

            def verify(path: Path) -> None:
                if path.stat().st_size != len(data) or _sha256_file(path) != expected_hash:
                    raise WorkspaceError("staged artifact verification failed")
                if validator is not None:
                    validator(path)

            return atomic_write_bytes(target, data, validator=verify, replace_attempts=replace_attempts)

    def write_text(self, relative: str | os.PathLike[str], text: str, **kwargs: object) -> Path:
        return self.write_bytes(relative, text.encode("utf-8"), **kwargs)

    def stage_artifact(self, relative: str | os.PathLike[str]) -> Path:
        """Reserve a same-directory temporary path with the final file extension."""
        with self.manager._job_lock(self.job_id):
            if self._is_archived():
                raise WorkspaceError("archived workspace is read-only")
            target = self.artifact_path(relative, create_parents=True)
            temporary = staged_path(target)
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(fd)
            return temporary

    def commit_staged_artifact(
        self,
        relative: str | os.PathLike[str],
        temporary: Path,
        *,
        validator: Callable[[Path], None],
        replace_attempts: int = 8,
    ) -> Path:
        with self.manager._job_lock(self.job_id):
            if self._is_archived():
                raise WorkspaceError("archived workspace is read-only")
            target = self.artifact_path(relative, create_parents=True)
            expected_parent = target.parent.resolve(strict=True)
            try:
                temp_resolved = temporary.resolve(strict=True)
            except OSError as exc:
                raise FileNotFoundError(temporary) from exc
            name_pattern = rf"^{re.escape(target.stem)}\.tmp-[0-9a-fA-F]{{12}}{re.escape(target.suffix)}$"
            if temp_resolved.parent != expected_parent or not re.fullmatch(name_pattern, temporary.name):
                raise SecurityException("staged artifact must be a same-directory temporary for this target")
            _assert_no_reparse(temporary, self.root)
            return atomic_promote_file(temporary, target, validator=validator, replace_attempts=replace_attempts)

    def read_bytes(
        self, relative: str | os.PathLike[str], *, validator: Callable[[bytes], None] | None = None
    ) -> bytes:
        target = self.artifact_path(relative)
        if not target.is_file():
            raise FileNotFoundError(target)
        data = target.read_bytes()
        if validator is not None:
            validator(data)
        return data

    def read_text(self, relative: str | os.PathLike[str]) -> str:
        return self.read_bytes(relative).decode("utf-8")


class ReadOnlySharedAssets:
    """Read-only API facade for shared assets; it never exposes a writable handle."""

    def __init__(self, manager: "WorkspaceManager") -> None:
        self._manager = manager

    def _asset_path(self, relative: str | os.PathLike[str]) -> Path:
        path = _contained(self._manager.shared_root, relative)
        _assert_no_reparse(path, self._manager.shared_root)
        return path

    def read_bytes(self, relative: str | os.PathLike[str]) -> bytes:
        with self.open_read(relative) as handle:
            return handle.read()

    def open_read(self, relative: str | os.PathLike[str]) -> BinaryIO:
        path = self._asset_path(relative)
        if not path.is_file():
            raise FileNotFoundError(path)
        return path.open("rb")

class WorkspaceManager:
    def __init__(self, data_root: Path, *, lock_timeout_seconds: float = 5.0) -> None:
        if not math.isfinite(lock_timeout_seconds) or lock_timeout_seconds <= 0:
            raise ValueError("lock timeout must be finite and positive")
        self.data_root = Path(data_root).expanduser().resolve(strict=False)
        self.storage_root = self.data_root / "storage"
        self.workspaces_root = self.storage_root / "workspaces"
        self.shared_root = self.storage_root / "shared"
        self._locks_root = self.workspaces_root / ".locks"
        self.lock_timeout_seconds = lock_timeout_seconds
        self.shared_assets = ReadOnlySharedAssets(self)

    def initialize(self) -> None:
        self.storage_root.mkdir(parents=True, exist_ok=True)
        _assert_no_reparse(self.storage_root, self.data_root)
        self.workspaces_root.mkdir(parents=True, exist_ok=True)
        _assert_no_reparse(self.workspaces_root, self.data_root)
        self.shared_root.mkdir(parents=True, exist_ok=True)
        _assert_no_reparse(self.shared_root, self.data_root)
        self._locks_root.mkdir(parents=True, exist_ok=True)
        _assert_no_reparse(self._locks_root, self.workspaces_root)

    def _owner_token(self, job_id: str) -> str:
        value = self._job_manifest(job_id)
        token = value.get("owner_token")
        return token if isinstance(token, str) else ""

    def _job_manifest(self, job_id: str) -> dict[str, object]:
        job_root = self.workspaces_root / job_id
        path = job_root / ".workspace.json"
        _assert_no_reparse(job_root, self.workspaces_root)
        _assert_no_reparse(path, job_root)
        return _load_json_object(path)

    def _job_lock(self, job_id: str) -> FileLock:
        _assert_no_reparse(self._locks_root, self.workspaces_root)
        lock_path = self._locks_root / f"{job_id}.lock"
        _assert_no_reparse(lock_path, self._locks_root)
        return FileLock(str(lock_path), timeout=self.lock_timeout_seconds)

    def _check_job_manifest(self, job_root: Path, job_id: str) -> str:
        if not job_root.exists():
            raise FileNotFoundError(job_root)
        _assert_no_reparse(job_root, self.workspaces_root)
        marker_path = _manifest_path(job_root)
        _assert_no_reparse(marker_path, job_root)
        marker = _load_json_object(marker_path)
        token = marker.get("owner_token")
        if marker.get("job_id") != job_id or not isinstance(token, str) or len(token) < 32:
            raise CorruptWorkspaceError("workspace ownership manifest is invalid")
        return token

    def create_workspace(self, job_id: str, deliverable_id: str | None = None) -> Workspace:
        validate_job_id(job_id)
        if deliverable_id is not None:
            validate_component(deliverable_id)
        self.initialize()
        job_root = self.workspaces_root / job_id
        try:
            with self._job_lock(job_id):
                _assert_no_reparse(job_root, self.workspaces_root)
                if not job_root.exists():
                    job_root.mkdir()
                    for name in WORKSPACE_DIRS:
                        (job_root / name).mkdir()
                    owner_token = os.urandom(24).hex()
                    atomic_write_json(_manifest_path(job_root), {
                        "schema_version": 1, "job_id": job_id, "owner_token": owner_token,
                        "lifecycle": "ACTIVE", "created_at_utc": _utc_now(),
                    })
                else:
                    owner_token = self._check_job_manifest(job_root, job_id)
                    if self._job_manifest(job_id).get("lifecycle") == "ARCHIVED":
                        raise WorkspaceError("archived workspace cannot be reopened for writes")
                if deliverable_id is None:
                    return Workspace(self, job_id, job_root, job_root)
                deliverable_root = job_root / "deliverables" / deliverable_id
                _assert_no_reparse(deliverable_root, job_root)
                if not deliverable_root.exists():
                    deliverable_root.mkdir()
                    for name in DELIVERABLE_DIRS:
                        (deliverable_root / name).mkdir()
                    atomic_write_json(_manifest_path(deliverable_root, ".deliverable.json"), {
                        "schema_version": 1, "job_id": job_id, "deliverable_id": deliverable_id,
                        "owner_token": owner_token, "lifecycle": "ACTIVE", "created_at_utc": _utc_now(),
                    })
                else:
                    marker_path = _manifest_path(deliverable_root, ".deliverable.json")
                    _assert_no_reparse(marker_path, deliverable_root)
                    marker = _load_json_object(marker_path)
                    if marker.get("job_id") != job_id or marker.get("deliverable_id") != deliverable_id or marker.get("owner_token") != owner_token:
                        raise CorruptWorkspaceError("deliverable ownership manifest is invalid")
                return Workspace(self, job_id, deliverable_root, job_root, deliverable_id)
        except Timeout as exc:
            raise WorkspaceError(f"timed out waiting for workspace creation lock for {job_id}") from exc

    def open_workspace(self, job_id: str, deliverable_id: str | None = None) -> Workspace:
        validate_job_id(job_id)
        job_root = self.workspaces_root / job_id
        token = self._check_job_manifest(job_root, job_id)
        if deliverable_id is None:
            return Workspace(self, job_id, job_root, job_root)
        validate_component(deliverable_id)
        root = job_root / "deliverables" / deliverable_id
        _assert_no_reparse(root, job_root)
        marker_path = _manifest_path(root, ".deliverable.json")
        _assert_no_reparse(marker_path, root)
        marker = _load_json_object(marker_path)
        if marker.get("job_id") != job_id or marker.get("deliverable_id") != deliverable_id or marker.get("owner_token") != token:
            raise CorruptWorkspaceError("deliverable ownership manifest is invalid")
        return Workspace(self, job_id, root, job_root, deliverable_id)

    def link_shared_asset(
        self, workspace: Workspace, shared_relative: str | os.PathLike[str], workspace_relative: str | os.PathLike[str]
    ) -> Path:
        relative = PureWindowsPath(os.fspath(workspace_relative))
        if not relative.parts or relative.parts[0].lower() != "render_public":
            raise SecurityException("shared hard links are allowed only inside render_public")
        with self._job_lock(workspace.job_id):
            if workspace._is_archived():
                raise WorkspaceError("archived workspace is read-only")
            source = self.shared_assets._asset_path(shared_relative)
            if not source.is_file():
                raise FileNotFoundError(source)
            source_stat = source.stat()
            if os.name == "nt":
                readonly = bool(getattr(source_stat, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_READONLY)
            else:
                readonly = not bool(source_stat.st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
            if not readonly:
                raise WorkspaceError("shared asset must have the Windows READONLY attribute before linking")
            target = workspace.artifact_path(workspace_relative, create_parents=True)
            if source_stat.st_dev != workspace.root.stat().st_dev:
                raise WorkspaceError("shared assets and job workspaces must be on the same volume for hard links")
            os.link(source, target)
            return target

    def protect_shared_asset(self, relative: str | os.PathLike[str]) -> None:
        """Intake-only operation: set a shared source file's read-only attribute."""
        self.initialize()
        path = self.shared_assets._asset_path(relative)
        if not path.is_file():
            raise FileNotFoundError(path)
        with self._job_lock("shared-assets"):
            os.chmod(path, stat.S_IREAD)

    async def cleanup_workspace(
        self,
        job_id: str,
        *,
        job_state: str,
        processes: ProcessSupervisor,
        log_retention_seconds: float | None = None,
    ) -> dict[str, list[str]]:
        if job_state not in TERMINAL_STATES:
            raise WorkspaceError(f"workspace cleanup is forbidden for non-terminal state {job_state}")
        if log_retention_seconds is not None and (not math.isfinite(log_retention_seconds) or log_retention_seconds < 0):
            raise ValueError("log retention must be finite and non-negative")
        workspace = self.open_workspace(job_id)
        async with processes.workspace_cleanup_guard(workspace.root):
            return await _await_cleanup_thread(self._cleanup_locked, workspace, log_retention_seconds)

    async def archive_workspace(
        self,
        job_id: str,
        *,
        job_state: str,
        processes: ProcessSupervisor,
        log_retention_seconds: float | None = None,
    ) -> dict[str, object]:
        if job_state not in TERMINAL_STATES:
            raise WorkspaceError(f"workspace archival is forbidden for non-terminal state {job_state}")
        if log_retention_seconds is not None and (not math.isfinite(log_retention_seconds) or log_retention_seconds < 0):
            raise ValueError("log retention must be finite and non-negative")
        workspace = self.open_workspace(job_id)
        async with processes.workspace_cleanup_guard(workspace.root):
            cleaned = await _await_cleanup_thread(
                self._cleanup_locked, workspace, log_retention_seconds, job_state
            )
            await processes.mark_workspace_archived(workspace.root)
            return {"job_id": job_id, "archive_state": job_state, "cleaned": cleaned, "workspace": str(workspace.root)}

    def _cleanup_locked(
        self, workspace: Workspace, log_retention_seconds: float | None, archive_state: str | None = None
    ) -> dict[str, list[str]]:
        with self._job_lock(workspace.job_id):
            workspace._manifest()
            root = workspace.root.resolve(strict=True)
            deleted: list[str] = []
            preserved: list[str] = []
            files, directories = _walk_workspace(root)
            published_records = self._archive_published_masters(workspace) if archive_state == "PUBLISHED" else []
            # Remove only the documented canonical transient directories.
            # Same-named user-created nested directories are not cleanup targets.
            cleanup_dirs = [root / name for name in ("frames", "render_public")]
            deliverables_root = root / "deliverables"
            if deliverables_root.is_dir():
                for deliverable_root in sorted(deliverables_root.iterdir(), key=lambda item: item.name):
                    _assert_no_reparse(deliverable_root, root)
                    if not deliverable_root.is_dir():
                        continue
                    validate_component(deliverable_root.name)
                    cleanup_dirs.extend(deliverable_root / name for name in ("frames", "render_public"))
            for target in cleanup_dirs:
                _assert_no_reparse(target, root)
                if target.is_dir():
                    _safe_remove_tree(target, root)
                    deleted.append(str(target.relative_to(root)))
            cutoff = None if log_retention_seconds is None else time.time() - log_retention_seconds
            for path in files:
                if not path.exists():
                    continue
                rel = path.relative_to(root)
                if any(part.lower() in PROTECTED_DIRS for part in rel.parts[:-1]):
                    preserved.append(str(rel))
                elif TEMP_FILE_RE.fullmatch(path.name):
                    _safe_unlink(path, root, hardlink_readonly=True)
                    deleted.append(str(rel))
                elif cutoff is not None and any(part.lower() == "logs" for part in rel.parts[:-1]) and path.stat().st_mtime <= cutoff:
                    _safe_unlink(path, root)
                    deleted.append(str(rel))
                else:
                    preserved.append(str(rel))
            if archive_state is not None:
                marker = workspace._manifest()
                marker["lifecycle"] = "ARCHIVED"
                marker["archive_state"] = archive_state
                marker["archived_at_utc"] = _utc_now()
                if archive_state == "PUBLISHED":
                    marker["published_archive"] = published_records
                atomic_write_json(_manifest_path(workspace.root), marker)
            return {"deleted": deleted, "preserved": preserved}

    def _archive_published_masters(self, workspace: Workspace) -> list[dict[str, object]]:
        candidates: list[tuple[str | None, Path]] = []
        deliverables = workspace.job_root / "deliverables"
        if deliverables.is_dir():
            for directory in sorted(deliverables.iterdir(), key=lambda item: item.name):
                _assert_no_reparse(directory, workspace.job_root)
                if not directory.is_dir():
                    continue
                validate_component(directory.name)
                marker_path = directory / ".deliverable.json"
                _assert_no_reparse(marker_path, directory)
                marker = _load_json_object(marker_path)
                if marker.get("job_id") != workspace.job_id:
                    raise CorruptWorkspaceError("deliverable ownership manifest is invalid")
                master = directory / "master.mp4"
                _assert_no_reparse(master, directory)
                if not master.is_file():
                    raise WorkspaceError(f"PUBLISHED deliverable is missing final master: {directory.name}")
                candidates.append((directory.name, master))
        root_master = workspace.job_root / "master.mp4"
        if not candidates and root_master.is_file():
            candidates.append((None, root_master))
        if not candidates:
            raise WorkspaceError("PUBLISHED archive requires at least one final master.mp4")

        published_root = self.storage_root / "published"
        published_root.mkdir(parents=True, exist_ok=True)
        _assert_no_reparse(published_root, self.data_root)
        job_archive = published_root / workspace.job_id
        job_archive.mkdir(parents=True, exist_ok=True)
        _assert_no_reparse(job_archive, published_root)
        records: list[dict[str, object]] = []
        for deliverable_id, source in candidates:
            _assert_no_reparse(source, workspace.job_root)
            parent = job_archive if deliverable_id is None else job_archive / deliverable_id
            parent.mkdir(parents=True, exist_ok=True)
            _assert_no_reparse(parent, job_archive)
            target = parent / "master.mp4"
            digest, size = _copy_verified_master(source, target)
            records.append({
                "deliverable_id": deliverable_id, "path": str(target.relative_to(self.data_root)),
                "sha256": digest, "size_bytes": size,
            })
        archive_manifest = job_archive / "archive_manifest.json"
        _assert_no_reparse(archive_manifest, job_archive)
        atomic_write_json(archive_manifest, {
            "job_id": workspace.job_id, "archived_at_utc": _utc_now(), "masters": records,
        })
        return records


def _walk_workspace(root: Path) -> tuple[list[Path], list[Path]]:
    files: list[Path] = []
    directories: list[Path] = []
    pending = [root]
    while pending:
        directory = pending.pop()
        for entry in os.scandir(directory):
            path = Path(entry.path)
            if _is_reparse(path):
                raise SecurityException(f"refusing to traverse symlink or junction during cleanup: {path}")
            if entry.is_dir(follow_symlinks=False):
                directories.append(path)
                pending.append(path)
            elif entry.is_file(follow_symlinks=False):
                files.append(path)
    return files, directories


def _preflight_tree(root: Path, boundary: Path) -> None:
    _assert_no_reparse(root, boundary)
    if root.is_dir():
        for entry in os.scandir(root):
            path = Path(entry.path)
            if _is_reparse(path):
                raise SecurityException(f"refusing to remove tree containing a symlink or junction: {path}")
            if entry.is_dir(follow_symlinks=False):
                _preflight_tree(path, boundary)


def _safe_remove_tree(root: Path, boundary: Path) -> None:
    _preflight_tree(root, boundary)
    if not root.is_dir():
        _safe_unlink(root, boundary, hardlink_readonly=True)
        return
    for entry in list(os.scandir(root)):
        path = Path(entry.path)
        if entry.is_dir(follow_symlinks=False):
            _safe_remove_tree(path, boundary)
        else:
            _safe_unlink(path, boundary, hardlink_readonly=True)
    root.rmdir()


def _safe_unlink(path: Path, boundary: Path, *, hardlink_readonly: bool = False) -> None:
    _assert_no_reparse(path, boundary)
    if not path.is_file():
        raise SecurityException(f"cleanup target is not a regular file: {path}")
    info = path.stat()
    readonly = bool(getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_READONLY", 1))
    if readonly and info.st_nlink > 1 and hardlink_readonly and os.name == "nt":
        _windows_unlink_ignoring_readonly(path)
        return
    if readonly and info.st_nlink > 1:
        raise WorkspaceError(f"refusing to clear read-only attribute on multiply-linked file: {path}")
    if readonly:
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
    path.unlink()


def _windows_unlink_ignoring_readonly(path: Path) -> None:
    """Delete this directory entry without changing a shared hard link's attributes."""
    if os.name != "nt":
        path.unlink()
        return
    import ctypes

    class DispositionInfoEx(ctypes.Structure):
        _fields_ = [("Flags", ctypes.c_uint32)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [
        ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
        ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
    ]
    kernel.CreateFileW.restype = ctypes.c_void_p
    kernel.SetFileInformationByHandle.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    kernel.SetFileInformationByHandle.restype = ctypes.c_int
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel.CloseHandle.restype = ctypes.c_int
    handle = kernel.CreateFileW(str(path), 0x00010000, 0x1 | 0x2 | 0x4, None, 3, 0x02000000, None)  # DELETE, share all, OPEN_EXISTING, BACKUP_SEMANTICS
    if handle in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        disposition = DispositionInfoEx(0x1 | 0x2 | 0x10)  # DELETE | POSIX_SEMANTICS | IGNORE_READONLY_ATTRIBUTE
        if not kernel.SetFileInformationByHandle(handle, 21, ctypes.byref(disposition), ctypes.sizeof(disposition)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        if not kernel.CloseHandle(handle):
            raise ctypes.WinError(ctypes.get_last_error())


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _copy_verified_master(source: Path, target: Path) -> tuple[str, int]:
    source_stat = source.stat()
    if source_stat.st_size <= 0:
        raise WorkspaceError(f"published master is empty: {source}")
    source_digest = hashlib.sha256()
    size = 0
    if target.exists():
        if _is_reparse(target) or not target.is_file():
            raise SecurityException(f"published archive target is not a regular file: {target}")
        digest = _sha256_file(target)
        if digest != _sha256_file(source) or target.stat().st_size != source_stat.st_size:
            raise WorkspaceError(f"published archive target already exists with different content: {target}")
        return digest, source_stat.st_size

    temporary = staged_path(target)
    try:
        with source.open("rb") as input_file, temporary.open("xb") as output_file:
            for chunk in iter(lambda: input_file.read(1024 * 1024), b""):
                output_file.write(chunk)
                source_digest.update(chunk)
                size += len(chunk)
            output_file.flush()
            os.fsync(output_file.fileno())
        after = source.stat()
        if (source_stat.st_size, source_stat.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise WorkspaceError(f"source master changed during archival: {source}")
        expected = source_digest.hexdigest()

        def verify(path: Path) -> None:
            if path.stat().st_size != size or _sha256_file(path) != expected:
                raise WorkspaceError("published master copy failed checksum verification")

        atomic_promote_file(temporary, target, validator=verify)
        return expected, size
    except AtomicReplaceError:
        raise
    except BaseException:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _await_cleanup_thread(function: Callable[..., object], *args: object) -> object:
    task = asyncio.create_task(asyncio.to_thread(function, *args))
    cancelled = False
    current = asyncio.current_task()
    while True:
        try:
            result = await asyncio.shield(task)
            break
        except asyncio.CancelledError:
            if task.cancelled():
                raise
            cancelled = True
            if current is not None:
                while current.cancelling():
                    current.uncancel()
    if cancelled:
        raise asyncio.CancelledError
    return result
