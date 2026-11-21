"""Windows-safe same-directory staged writes."""

from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path
from typing import Callable


class AtomicReplaceError(OSError):
    def __init__(self, message: str, temporary_path: Path) -> None:
        self.temporary_path = temporary_path
        super().__init__(message)


def staged_path(target: Path) -> Path:
    return target.with_name(f"{target.stem}.tmp-{secrets.token_hex(6)}{target.suffix}")


def atomic_promote_file(
    temporary: Path,
    target: Path,
    *,
    validator: Callable[[Path], None],
    replace_attempts: int = 8,
) -> Path:
    """Fsync and validate an existing same-directory stage before promotion."""
    if replace_attempts < 1:
        raise ValueError("replace_attempts must be positive")
    if temporary.parent.resolve(strict=True) != target.parent.resolve(strict=True):
        raise ValueError("staged file and target must share a directory")
    if temporary.is_symlink() or not temporary.is_file():
        raise ValueError("staged output must be an ordinary file")
    try:
        with temporary.open("r+b") as handle:
            handle.flush()
            os.fsync(handle.fileno())
        validator(temporary)
        delay = 0.05
        for attempt in range(replace_attempts):
            try:
                os.replace(temporary, target)
                return target
            except PermissionError as exc:
                if attempt + 1 >= replace_attempts:
                    raise AtomicReplaceError(
                        f"target remained locked after {replace_attempts} replace attempts", temporary
                    ) from exc
                time.sleep(delay)
                delay *= 2
    except AtomicReplaceError:
        raise
    except BaseException:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    raise AssertionError("unreachable")


def atomic_write_bytes(
    target: Path,
    data: bytes,
    *,
    validator: Callable[[Path], None] | None = None,
    replace_attempts: int = 8,
) -> Path:
    """Flush and verify a same-directory temp, then atomically replace target.

    The verified temporary file is preserved if Windows keeps the destination
    locked, so callers can inspect/retry it without losing valid output.
    """
    if replace_attempts < 1:
        raise ValueError("replace_attempts must be positive")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = staged_path(target)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(temporary, flags, 0o600)
    try:
        with os.fdopen(fd, "wb", closefd=True) as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if validator is not None:
            validator(temporary)
        delay = 0.05
        for attempt in range(replace_attempts):
            try:
                os.replace(temporary, target)
                return target
            except PermissionError as exc:
                if attempt + 1 >= replace_attempts:
                    raise AtomicReplaceError(
                        f"target remained locked after {replace_attempts} replace attempts",
                        temporary,
                    ) from exc
                time.sleep(delay)
                delay *= 2
        raise AssertionError("unreachable")
    except AtomicReplaceError:
        raise
    except BaseException:
        # Do not leave incomplete temp data behind. Verified temps are preserved
        # only for the specific locked-target failure above.
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def atomic_create_bytes(target: Path, data: bytes) -> Path:
    """Write ``data`` to a new file at ``target``, never replacing an existing file.

    The bytes go to a flushed, fsynced same-directory stage that is then hard-linked to ``target``. The link
    fails with :class:`FileExistsError` if ``target`` already exists, on every platform, so an existing
    artifact can never be overwritten. The stage is always removed.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = staged_path(target)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb", closefd=True) as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temporary, target)
        return target
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def atomic_write_text(target: Path, text: str, **kwargs: object) -> Path:
    return atomic_write_bytes(target, text.encode("utf-8"), **kwargs)


def atomic_write_json(target: Path, value: object, **kwargs: object) -> Path:
    serialized = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    return atomic_write_text(target, serialized, **kwargs)
