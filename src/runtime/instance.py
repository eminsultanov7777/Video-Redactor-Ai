"""Single-instance lock and diagnostic PID file."""

from __future__ import annotations

import os
from pathlib import Path

from filelock import FileLock, Timeout

from src.runtime.atomic import atomic_write_text


class AlreadyRunningError(RuntimeError):
    pass


class SingleInstance:
    def __init__(self, run_dir: Path) -> None:
        self.run_dir = run_dir
        self.lock_path = run_dir / "backend.lock"
        self.pid_path = run_dir / "backend.pid"
        self._lock = FileLock(str(self.lock_path), timeout=0)
        self._acquired = False

    def acquire(self) -> None:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        try:
            self._lock.acquire()
        except Timeout as exc:
            raise AlreadyRunningError("another backend instance holds DATA_ROOT\\run\\backend.lock") from exc
        self._acquired = True
        try:
            atomic_write_text(self.pid_path, f"{os.getpid()}\n")
        except BaseException:
            self._lock.release()
            self._acquired = False
            raise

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
            self._lock.release()
            self._acquired = False
