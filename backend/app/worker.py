"""Background worker process: ``python -m app.worker``.

M0 scope: hold the worker single-instance lock, open the database, write a
heartbeat every few seconds and stop cleanly on Ctrl+C / Ctrl+Break. The job
queue and handlers arrive in milestone M1.
"""

from __future__ import annotations

from app.runtime.interpreter import require_supported_python

require_supported_python()

import logging  # noqa: E402
import os  # noqa: E402
import secrets  # noqa: E402
import signal  # noqa: E402
import socket  # noqa: E402
import sys  # noqa: E402
import threading  # noqa: E402

from app.config import APP_VERSION, Settings  # noqa: E402
from app.db.engine import Database  # noqa: E402
from app.db.models import WorkerHeartbeat, utc_now  # noqa: E402
from app.db.schema import ensure_database  # noqa: E402
from app.runtime.instance import AlreadyRunningError, SingleInstance  # noqa: E402
from app.runtime.logging_setup import configure_logging  # noqa: E402
from app.storage.paths import DataLayout  # noqa: E402

EXIT_ALREADY_RUNNING = 3
log = logging.getLogger("studio.worker")


def new_worker_id() -> str:
    return f"{socket.gethostname()[:32]}-{os.getpid()}-{secrets.token_hex(3)}"


class Heartbeat:
    def __init__(self, database: Database, worker_id: str) -> None:
        self.database = database
        self.worker_id = worker_id
        self.started_at = utc_now()

    def beat(self, status: str = "running") -> None:
        with self.database.write() as session:
            session.merge(WorkerHeartbeat(
                worker_id=self.worker_id, pid=os.getpid(), status=status, version=APP_VERSION,
                started_at=self.started_at, last_seen_at=utc_now(),
            ))


def run(settings: Settings, stop: threading.Event, *, max_beats: int | None = None) -> int:
    layout = DataLayout(settings.data_root)
    layout.ensure()
    instance = SingleInstance(layout.folder("run") / "worker")
    try:
        instance.acquire()
    except AlreadyRunningError:
        print("another studio worker is already running for this data root", file=sys.stderr)
        return EXIT_ALREADY_RUNNING
    database: Database | None = None
    heartbeat: Heartbeat | None = None
    try:
        configure_logging(layout.folder("logs"), filename="worker.log")
        ensure_database(layout.database_path)
        database = Database(layout.database_path)
        heartbeat = Heartbeat(database, new_worker_id())
        log.info("worker %s started (pid %s)", heartbeat.worker_id, os.getpid())
        beats = 0
        while True:
            heartbeat.beat()
            beats += 1
            if max_beats is not None and beats >= max_beats:
                break
            if stop.wait(settings.worker_heartbeat_seconds):
                break
        return 0
    finally:
        if heartbeat is not None:
            try:
                heartbeat.beat("stopped")
            except Exception:  # a failed final beat must not hide the original exit reason
                log.exception("could not record worker stop")
            log.info("worker %s stopped", heartbeat.worker_id)
        if database is not None:
            database.dispose()
        instance.release()


def _install_signal_handlers(stop: threading.Event) -> None:
    def _handler(_signum: int, _frame: object) -> None:
        stop.set()

    signal.signal(signal.SIGINT, _handler)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _handler)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handler)


def main() -> int:
    stop = threading.Event()
    _install_signal_handlers(stop)
    return run(Settings(), stop)


if __name__ == "__main__":
    raise SystemExit(main())
