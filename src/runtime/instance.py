"""Single-instance lock and diagnostic PID file."""

from __future__ import annotations

import os
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    msvcrt = None  # type: ignore[assignment]

from filelock import FileLock, Timeout

from src.runtime.atomic import atomic_write_text


class AlreadyRunningError(RuntimeError):
    pass


class SingleInstance:
    def __init__(self, run_dir: Path) -> None:
        self.run_dir = run_dir
        self.lock_path = run_dir / "backend.lock"
        self.pid_path = run_dir / "backend.pid"
        self._lock = FileLock(str(self.lock_path), timeout=0) if os.name != "nt" else None
        self._windows_fd: int | None = None
        self._acquired = False

    def acquire(self) -> None:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            self._acquire_windows_lock()
        else:
            assert self._lock is not None
            try:
                self._lock.acquire()
            except Timeout as exc:
                raise AlreadyRunningError("another backend instance holds DATA_ROOT\\run\\backend.lock") from exc
        self._acquired = True
        try:
            atomic_write_text(self.pid_path, f"{os.getpid()}\n")
        except BaseException:
            self._release_lock()
            self._acquired = False
            raise

    def _acquire_windows_lock(self) -> None:
        assert msvcrt is not None
        try:
            try:
                fd = os.open(self.lock_path, os.O_RDWR)
            except FileNotFoundError:
                try:
                    fd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
                except FileExistsError:
                    fd = os.open(self.lock_path, os.O_RDWR)
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                os.close(fd)
                raise AlreadyRunningError("another backend instance holds DATA_ROOT\\run\\backend.lock") from exc
            self._windows_fd = fd
        except AlreadyRunningError:
            raise
        except OSError as exc:
            raise RuntimeError(f"could not open DATA_ROOT lock file: {exc}") from exc

    def _release_lock(self) -> None:
        if os.name == "nt":
            if self._windows_fd is not None:
                assert msvcrt is not None
                fd, self._windows_fd = self._windows_fd, None
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                finally:
                    os.close(fd)
        elif self._lock is not None:
            self._lock.release()

    def release(self) -> None:
        if not self._acquired:
            return
        try:
            current = self.pid_path.read_text(encoding="utf-8").strip()
            if current == str(os.getpid()):
                self.pid_path.unlink(missing_ok=True)
        except FileNotFoundError:
            pass
        finally:
            self._release_lock()
            self._acquired = False
