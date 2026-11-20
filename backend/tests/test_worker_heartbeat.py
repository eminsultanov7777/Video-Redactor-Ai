from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.db.engine import Database
from app.db.models import WorkerHeartbeat, utc_now
from app.services.system import worker_status
from app.worker import EXIT_ALREADY_RUNNING, run

BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _rows(layout) -> list[WorkerHeartbeat]:
    database = Database(layout.database_path)
    try:
        with database.read() as session:
            return list(session.scalars(select(WorkerHeartbeat)))
    finally:
        database.dispose()


def _safe_rows(layout) -> list[WorkerHeartbeat]:
    """Rows once the schema exists; the worker under test may still be creating it."""
    if not layout.database_path.exists():
        return []
    try:
        return _rows(layout)
    except OperationalError:
        return []


def test_run_beats_then_records_a_clean_stop(settings, layout):
    assert run(settings, threading.Event(), max_beats=2) == 0
    (row,) = _rows(layout)
    assert row.status == "stopped" and row.pid == os.getpid()
    database = Database(layout.database_path)
    try:
        assert worker_status(database, offline_after_seconds=15).online is False
    finally:
        database.dispose()


def test_stop_event_ends_the_loop_promptly(settings, layout):
    stop = threading.Event()
    thread = threading.Thread(target=run, args=(settings, stop))
    thread.start()
    deadline = time.monotonic() + 20
    while not _safe_rows(layout):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    started = time.monotonic()
    stop.set()
    thread.join(timeout=10)
    assert not thread.is_alive() and time.monotonic() - started < 5
    assert _rows(layout)[0].status == "stopped"


def _spawn_worker(settings) -> subprocess.Popen[bytes]:
    env = {**os.environ, "STUDIO_DATA_ROOT": str(settings.data_root), "STUDIO_WORKER_HEARTBEAT_SECONDS": "0.2"}
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    return subprocess.Popen([sys.executable, "-m", "app.worker"], cwd=BACKEND_ROOT, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags)


def _kill_tree(process: subprocess.Popen[bytes], interpreter_pid: int | None = None) -> None:
    """Hard-kill the worker and its children (the venv launcher starts the interpreter as a child).

    taskkill returns before Windows has finished tearing the processes down; until then the killed
    interpreter can still hold the SQLite shared-memory file, so wait for that exact process to be gone.
    """
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, check=False)
    else:
        process.kill()
    process.wait(timeout=30)
    if interpreter_pid is not None and os.name == "nt":
        from tests.test_job_object_membership import _wait_dead

        assert _wait_dead(interpreter_pid, timeout=30), "the killed worker interpreter did not exit"


def _wait_online(layout, timeout: float = 30) -> WorkerHeartbeat:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        rows = [row for row in _safe_rows(layout) if row.status == "running"]
        if rows:
            return rows[0]
        time.sleep(0.1)
    raise AssertionError("worker never reported a heartbeat")


def test_worker_process_is_single_instance_and_stops_on_ctrl_break(settings, layout):
    first = _spawn_worker(settings)
    try:
        row = _wait_online(layout)
        # The venv python.exe may be a launcher that starts the interpreter as a child, so the
        # recorded pid is not necessarily first.pid; it is never this test process.
        assert row.pid != os.getpid()
        second = _spawn_worker(settings)
        _, stderr = second.communicate(timeout=60)
        assert second.returncode == EXIT_ALREADY_RUNNING
        assert b"already running" in stderr
        first.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
        assert first.wait(timeout=30) == 0
    finally:
        if first.poll() is None:
            _kill_tree(first)
    assert {row.status for row in _rows(layout)} == {"stopped"}


def test_a_killed_worker_goes_offline_after_the_threshold(settings, layout):
    process = _spawn_worker(settings)
    pid = None
    try:
        pid = _wait_online(layout).pid
    finally:
        _kill_tree(process, pid)
    database = Database(layout.database_path)
    try:
        assert worker_status(database, offline_after_seconds=15).online is True  # last beat is still fresh
        later = utc_now() + timedelta(seconds=16)
        assert worker_status(database, offline_after_seconds=15, now=later).online is False
    finally:
        database.dispose()


@pytest.mark.skipif(os.name != "nt", reason="lock semantics checked on Windows")
def test_worker_lock_is_released_after_a_hard_kill(settings, layout):
    process = _spawn_worker(settings)
    pid = None
    try:
        pid = _wait_online(layout).pid
    finally:
        _kill_tree(process, pid)
    assert run(settings, threading.Event(), max_beats=1) == 0
