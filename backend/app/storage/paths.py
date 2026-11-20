"""Data-root folder layout and containment checks.

Nothing in this module deletes files. Callers resolve user-influenced relative
paths through :meth:`DataLayout.resolve_inside`, which refuses anything that
escapes the data root (``..``, absolute paths, drive letters, reparse points).
"""

from __future__ import annotations

import shutil
import stat
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath

from app.storage.acl import broad_access, make_private

FOLDERS = ("db", "media", "projects", "exports", "backups", "logs", "models", "run")
#: Folders holding data other local accounts must not read (database, backups, logs, session token).
SENSITIVE_FOLDERS = ("db", "backups", "logs", "run")
REPOSITORY_ROOT = Path(__file__).resolve().parents[3]


class PathOutsideDataRootError(ValueError):
    pass


def _is_reparse_point(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


@dataclass(frozen=True)
class DataLayout:
    root: Path

    def __post_init__(self) -> None:
        resolved = self.root.expanduser().resolve(strict=False)
        if resolved == REPOSITORY_ROOT or REPOSITORY_ROOT in resolved.parents:
            raise ValueError("the data root must not be inside the source repository")
        object.__setattr__(self, "root", resolved)

    @property
    def database_path(self) -> Path:
        return self.root / "db" / "studio.sqlite"

    def folder(self, name: str) -> Path:
        if name not in FOLDERS:
            raise KeyError(name)
        return self.root / name

    def ensure(self) -> None:
        """Create the root and the standard folders; refuse reparse points.

        A data root created here gets a private access list (current user, SYSTEM,
        Administrators) that its folders inherit. An existing root's access list is
        left unchanged; see :meth:`access_warnings`.
        """
        existed = self.root.exists()
        self.root.mkdir(parents=True, exist_ok=True)
        if _is_reparse_point(self.root):
            raise ValueError("the data root must not be a symbolic link or junction")
        if not existed:
            make_private(self.root)
        for name in FOLDERS:
            path = self.root / name
            path.mkdir(exist_ok=True)
            if _is_reparse_point(path) or not path.is_dir():
                raise ValueError(f"data folder {name!r} must be a real directory")

    def access_warnings(self) -> dict[str, list[str]]:
        """Sensitive folders that broad groups (Everyone, Users, ...) can access, with those groups."""
        result = {}
        for name in SENSITIVE_FOLDERS:
            groups = broad_access(self.root / name)
            if groups:
                result[name] = groups
        return result

    def resolve_inside(self, relative: str) -> Path:
        """Resolve a relative path under the data root, refusing any escape."""
        if not relative or "\x00" in relative:
            raise PathOutsideDataRootError("empty or invalid relative path")
        windows, posix = PureWindowsPath(relative), PurePosixPath(relative.replace("\\", "/"))
        if windows.drive or windows.root or posix.is_absolute() or ".." in posix.parts:
            raise PathOutsideDataRootError(f"path escapes the data root: {relative!r}")
        candidate = self.root.joinpath(*posix.parts)
        current = self.root
        for part in posix.parts:
            current = current / part
            if _is_reparse_point(current):
                raise PathOutsideDataRootError(f"path crosses a reparse point: {relative!r}")
        resolved = candidate.resolve(strict=False)
        if resolved != self.root and self.root not in resolved.parents:
            raise PathOutsideDataRootError(f"path escapes the data root: {relative!r}")
        return resolved


def free_disk_bytes(path: Path) -> int:
    target = path
    while not target.exists() and target.parent != target:
        target = target.parent
    return shutil.disk_usage(target).free
