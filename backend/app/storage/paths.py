"""Data-root folder layout and containment checks.

Nothing in this module deletes files. Callers resolve user-influenced relative
paths through :meth:`DataLayout.resolve_inside`, which refuses anything that
escapes the data root (``..``, absolute paths, drive letters, reparse points).

The configured data root is validated *as configured*, before it is resolved:
no component of the path may be a junction or symbolic link, and the root
itself may not be any reparse point. Resolving first would follow a junction to
its target and hide it. The same checks run again immediately before and after
the root is created, so a link swapped in meanwhile is caught, and a root that
did not exist always receives the private access list.
"""

from __future__ import annotations

import os
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath

from app.storage.acl import broad_access, make_private

FOLDERS = ("db", "media", "projects", "exports", "backups", "logs", "models", "run")
#: Folders holding data other local accounts must not read (database, backups, logs, session token).
SENSITIVE_FOLDERS = ("db", "backups", "logs", "run")
REPOSITORY_ROOT = Path(__file__).resolve().parents[3]


IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003
IO_REPARSE_TAG_SYMLINK = 0xA000000C
FILE_ATTRIBUTE_REPARSE_POINT = 0x400


class PathOutsideDataRootError(ValueError):
    pass


class UnsafeDataRootError(ValueError):
    """The configured data root is, or passes through, a junction or symbolic link."""


def reparse_kind(path: Path) -> str | None:
    """``"junction"``, ``"symbolic link"``, ``"reparse point"`` (other tags) or ``None``."""
    try:
        info = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    if stat.S_ISLNK(info.st_mode):
        return "symbolic link"
    if not getattr(info, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT:
        return None
    tag = getattr(info, "st_reparse_tag", 0)
    if tag == IO_REPARSE_TAG_MOUNT_POINT:
        return "junction"
    if tag == IO_REPARSE_TAG_SYMLINK:
        return "symbolic link"
    return "reparse point"


def _is_reparse_point(path: Path) -> bool:
    return reparse_kind(path) is not None


def check_configured_root(root: Path) -> None:
    """Reject a data root that is, or lies beneath, a junction or symbolic link.

    ``root`` must be absolute and is inspected component by component without
    following links. Ancestors may carry other reparse tags (for example cloud-file
    placeholders); the root itself may not be any reparse point.
    """
    if not root.is_absolute():
        raise UnsafeDataRootError("the data root must be an absolute path")
    for component in (*reversed(root.parents), root):
        kind = reparse_kind(component)
        if kind in ("junction", "symbolic link"):
            raise UnsafeDataRootError(f"the data root path goes through a {kind}: {component}")
    kind = reparse_kind(root)
    if kind is not None:
        raise UnsafeDataRootError(f"the data root itself is a {kind}: {root}")


@dataclass(frozen=True)
class DataLayout:
    root: Path

    def __post_init__(self) -> None:
        # Validate the path as configured, before anything resolves (and so hides) a link.
        configured = Path(os.path.abspath(self.root.expanduser()))
        check_configured_root(configured)
        resolved = configured.resolve(strict=False)
        if resolved == REPOSITORY_ROOT or REPOSITORY_ROOT in resolved.parents:
            raise ValueError("the data root must not be inside the source repository")
        object.__setattr__(self, "_configured", configured)
        object.__setattr__(self, "root", resolved)

    def _revalidate(self) -> None:
        """Check the configured path again right before using it (a link may have been swapped in)."""
        configured: Path = object.__getattribute__(self, "_configured")
        check_configured_root(configured)
        if configured.resolve(strict=False) != self.root:
            raise UnsafeDataRootError(f"the data root now resolves elsewhere: {configured}")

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
        self._revalidate()
        existed = os.path.lexists(self.root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._revalidate()  # nothing was swapped in while the folder was being created
        if not existed:
            make_private(self.root)
        for name in FOLDERS:
            path = self.root / name
            if _is_reparse_point(path):
                raise UnsafeDataRootError(f"data folder {name!r} must be a real directory, not a link")
            path.mkdir(exist_ok=True)
            if _is_reparse_point(path) or not path.is_dir():
                raise UnsafeDataRootError(f"data folder {name!r} must be a real directory")

    def access_warnings(self) -> dict[str, list[str]]:
        """Sensitive folders that are not private: broad groups allowed in, or rules needing review."""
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
