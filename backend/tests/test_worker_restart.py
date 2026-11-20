"""Kill a real worker process mid-job and check the restart rule end to end."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.config import Settings
from app.db.engine import Database
from app.db.models import WorkerHeartbeat
from app.db.schema import ensure_database
from app.jobs.catalog import default_registry
from app.jobs.queue import JobQueue
from tests.test_job_object_membership import _alive, _wait_dead

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows process control")

BACKEND_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def env(settings):
    return {
        **os.environ,
        "STUDIO_DATA_ROOT": str(settings.data_root),
        "STUDIO_ENABLE_DEMO_JOBS": "1",
        "STUDIO_JOB_LEASE_SECONDS": "3",
        "STUDIO_JOB_HEARTBEAT_SECONDS": "1",
        "STUDIO_WORKER_HEARTBEAT_SECONDS": "0.5",
    }


@pytest.fixture
def queue(layout):
    ensure_database(layout.database_path)
    database = Database(layout.database_path)
    yield JobQueue(database)
    database.dispose()


@pytest.fixture
def registry(settings):
    return default_registry(Settings(data_root=settings.data_root, enable_demo_jobs=True))


class Worker:
    def __init__(self, env: dict[str, str]) -> None:
        self.process = subprocess.Popen([sys.executable, "-m", "app.worker"], cwd=BACKEND_ROOT, env=env,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def interpreter_pid(self, queue: JobQueue, timeout: float = 60) -> int:
        """PID of the Python interpreter running the worker (the venv launcher may sit in between)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                with queue.database.read() as session:
                    pids = list(session.scalars(select(WorkerHeartbeat.pid).where(WorkerHeartbeat.status == "running")))
            except OperationalError:
                pids = []
            alive = [pid for pid in pids if _alive(pid)]
            if alive:
                return alive[0]
            time.sleep(0.1)
        raise AssertionError("worker never reported a heartbeat")

    def hard_kill_interpreter(self, queue: JobQueue) -> None:
        pid = self.interpreter_pid(queue)
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, check=True)
        assert _wait_dead(pid)
        self.cleanup()

    def cleanup(self) -> None:
        subprocess.run(["taskkill", "/PID", str(self.process.pid), "/T", "/F"], capture_output=True, check=False)
        self.process.wait(timeout=30)


def wait_for(condition, timeout: float = 90, message: str = "condition not reached"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = condition()
        if value:
            return value
        time.sleep(0.1)
    raise AssertionError(message)


def step_status(queue: JobQueue, job_id: str, name: str) -> str | None:
    step = queue.step(job_id, name)
    return None if step is None else step.status


def test_resumable_job_continues_after_a_crash_without_rerunning_finished_steps(env, queue, registry, layout):
    job = registry.enqueue(queue, "demo.steps", {"steps": 3, "step_seconds": 2})
    worker = Worker(env)
    try:
        wait_for(lambda: step_status(queue, job.id, "step-2") == "running", message="step 2 never started")
        worker.hard_kill_interpreter(queue)
    finally:
        worker.cleanup()
    second = Worker(env)
    try:
        wait_for(lambda: queue.get(job.id).status == "succeeded", message="job did not resume to success")
    finally:
        second.cleanup()
    done = queue.get(job.id)
    assert done.attempts == 2
    runs = (layout.root / "projects" / "_jobs" / job.id / "runs.log").read_text().split()
    assert runs.count("step-1") == 1, runs  # finished and verified: skipped on resume
    assert runs.count("step-2") == 2, runs  # was running when the worker died: rerun
    assert runs[-1] == "step-3"
    for name in ("step-1", "step-2", "step-3"):
        assert step_status(queue, job.id, name) == "succeeded"


@pytest.mark.parametrize("job_type, expected", [("demo.no_retry", "failed"), ("demo.verify", "needs_verification")])
def test_non_resumable_jobs_are_failed_or_flagged_after_a_crash(env, queue, registry, job_type, expected):
    job = registry.enqueue(queue, job_type, {"steps": 2, "step_seconds": 5})
    worker = Worker(env)
    try:
        wait_for(lambda: step_status(queue, job.id, "step-1") == "running", message="job never started")
        worker.hard_kill_interpreter(queue)
    finally:
        worker.cleanup()
    second = Worker(env)
    try:
        wait_for(lambda: queue.get(job.id).status == expected, message=f"job did not become {expected}")
        time.sleep(2)  # and it is not picked up again
        assert queue.get(job.id).status == expected and queue.get(job.id).attempts == 1
    finally:
        second.cleanup()
    assert "interrupted" in (queue.get(job.id).error_redacted or "")


def test_a_crashed_worker_leaves_no_orphaned_child_process(env, queue, registry, layout):
    job = registry.enqueue(queue, "demo.steps", {"steps": 2, "step_seconds": 0, "child_seconds": 120})
    pid_file = layout.root / "projects" / "_jobs" / job.id / "child.pid"
    worker = Worker(env)
    try:
        wait_for(lambda: pid_file.is_file() and pid_file.read_text(), message="child never started")
        child_pid = int(pid_file.read_text())
        assert _alive(child_pid)
        # Kill only the worker interpreter, not its process tree: the Job Object must take the child down.
        worker.hard_kill_interpreter(queue)
        assert _wait_dead(child_pid), "the job's child process outlived the worker"
    finally:
        worker.cleanup()
