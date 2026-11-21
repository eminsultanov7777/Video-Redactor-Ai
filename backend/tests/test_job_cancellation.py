"""Cancellation and shutdown must never leave thread-backed side effects running.

Each test blocks a side-effecting operation on a ``threading.Event`` so the race is
deterministic: the stop request is made while the operation is known to be inside its thread.
"""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path

import pytest

from app.config import Settings
from app.db.engine import Database
from app.db.models import utc_now
from app.db.schema import ensure_database
from app.jobs import handlers
from app.jobs.catalog import default_registry
from app.jobs.queue import JobQueue, JobStateError
from app.jobs.runtime import HandlerRegistry, JobContext, JobRunner, JobType
from app.jobs.states import RetryPolicy


@pytest.fixture
def database(layout):
    ensure_database(layout.database_path)
    value = Database(layout.database_path)
    yield value
    value.dispose()


@pytest.fixture
def queue(database):
    return JobQueue(database, lease_seconds=2)


def runner(queue, registry, layout, worker_id="w1") -> JobRunner:
    return JobRunner(queue, registry, layout, worker_id=worker_id, heartbeat_seconds=0.2, poll_seconds=0.05,
                     recover_seconds=0.2)


class Blocker:
    """A side-effecting operation that waits inside its thread until released."""

    def __init__(self, marker: Path) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.marker = marker
        self.calls = 0
        self.finished_at: float | None = None

    def __call__(self) -> None:
        self.calls += 1
        self.entered.set()
        assert self.release.wait(30), "test never released the operation"
        self.marker.write_text("side effect\n", encoding="utf-8")
        self.finished_at = time.time()


def blocking_registry(blocker: Blocker) -> HandlerRegistry:
    async def handler(ctx: JobContext) -> None:
        async def action(_path):
            await ctx.run_blocking(blocker)

        await ctx.step("write", action)

    return HandlerRegistry([JobType("t.blocking", handler, RetryPolicy.RESUME, heavy=True)])


async def wait_until(predicate, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while not await asyncio.to_thread(predicate):
        assert time.monotonic() < deadline, "condition not reached"
        await asyncio.sleep(0.05)


async def test_user_cancel_waits_for_the_thread_and_keeps_the_job_owned(queue, layout, tmp_path):
    blocker = Blocker(tmp_path / "effect.txt")
    registry = blocking_registry(blocker)
    job = registry.enqueue(queue, "t.blocking")
    work = runner(queue, registry, layout)
    stop = asyncio.Event()
    task = asyncio.create_task(work.run(stop))
    try:
        await asyncio.to_thread(blocker.entered.wait, 20)
        queue.request_cancel(job.id)
        # Longer than the 2 s lease: the lease must keep being renewed while the thread runs.
        await asyncio.sleep(3.0)
        current = queue.get(job.id)
        assert current.status == "running" and current.cancel_requested == 1
        assert current.lease_expires_at > utc_now(), "the lease lapsed while the operation was still running"
        assert work.active_job_ids() == [job.id], "the worker slot was released while the thread still runs"
        assert not blocker.marker.exists()
        assert queue.recover_expired() == []
        with pytest.raises(JobStateError):
            queue.retry(job.id)  # no overlapping retry while the operation can still write
        blocker.release.set()
        await wait_until(lambda: queue.get(job.id).status == "cancelled")
    finally:
        blocker.release.set()
        stop.set()
        await asyncio.wait_for(task, timeout=30)
    done = queue.get(job.id)
    assert blocker.calls == 1 and blocker.marker.exists()
    assert blocker.finished_at is not None and blocker.finished_at <= done.finished_at.timestamp() + 0.001, \
        "the side effect happened after the job was reported cancelled"
    step = queue.step(job.id, "write")
    assert step.status == "succeeded", "the completed operation must be recorded truthfully"
    assert any("waiting for the running operation to finish safely" in line.message_redacted
               for line in queue.logs(job.id))
    assert work.active_job_ids() == []


async def test_worker_shutdown_waits_for_the_thread_then_hands_the_job_back(queue, layout, tmp_path):
    blocker = Blocker(tmp_path / "effect.txt")
    registry = blocking_registry(blocker)
    job = registry.enqueue(queue, "t.blocking")
    stop = asyncio.Event()
    task = asyncio.create_task(runner(queue, registry, layout).run(stop))
    await asyncio.to_thread(blocker.entered.wait, 20)
    stop.set()
    await asyncio.sleep(1.0)
    assert not task.done(), "shutdown returned while thread-backed work was still running"
    assert not blocker.marker.exists()
    blocker.release.set()
    await asyncio.wait_for(task, timeout=30)
    assert blocker.marker.exists(), "shutdown returned before the operation had finished"
    stopped = queue.get(job.id)
    assert stopped.status == "running" and stopped.lease_expires_at <= utc_now()  # lease handed back
    assert queue.step(job.id, "write").status == "succeeded"
    # The restart rule requeues it; the next attempt skips the completed step: no second side effect.
    assert [r.status.value for r in queue.recover_expired()] == ["queued"]
    second = asyncio.Event()
    resumed = asyncio.create_task(runner(queue, registry, layout, worker_id="w2").run(second))
    try:
        await wait_until(lambda: queue.get(job.id).status == "succeeded")
    finally:
        second.set()
        await asyncio.wait_for(resumed, timeout=30)
    assert blocker.calls == 1


async def test_cancelling_a_real_backup_never_reports_cancelled_before_the_backup_is_done(
        queue, layout, settings, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    original = handlers._produce_backup
    completed: list[float] = []

    def blocked_backup(ctx):
        entered.set()
        assert release.wait(30)
        path = original(ctx)
        completed.append(time.time())
        return path

    monkeypatch.setattr(handlers, "_produce_backup", blocked_backup)
    registry = default_registry(settings)
    job = registry.enqueue(queue, "system.backup")
    stop = asyncio.Event()
    task = asyncio.create_task(runner(queue, registry, layout).run(stop))
    try:
        await asyncio.to_thread(entered.wait, 20)
        queue.request_cancel(job.id)
        await asyncio.sleep(1.0)
        assert queue.get(job.id).status == "running"
        assert list(layout.folder("backups").glob("*.sqlite")) == []
        release.set()
        await wait_until(lambda: queue.get(job.id).status == "cancelled")
    finally:
        release.set()
        stop.set()
        await asyncio.wait_for(task, timeout=30)
    done = queue.get(job.id)
    backups = list(layout.folder("backups").glob("*.sqlite"))
    assert len(backups) == 1 and completed and completed[0] <= done.finished_at.timestamp() + 0.001
    step = queue.step(job.id, "backup")
    # The backup that did complete is recorded with its identity, even though the job was cancelled.
    assert step.status == "succeeded" and step.output_path == f"backups/{backups[0].name}"
    assert done.result_json is None


def test_settings_still_reject_a_heartbeat_longer_than_half_the_lease(tmp_path):
    with pytest.raises(ValueError):
        Settings(data_root=tmp_path, job_lease_seconds=2, job_heartbeat_seconds=1.5)


async def test_shutdown_releases_the_lease_only_after_an_in_flight_heartbeat_has_returned(queue, layout):
    """Barrier-controlled regression for the shutdown lease race.

    The lease keeper's heartbeat is held inside its thread while the worker shuts down. ``release_lease``
    must not run until that heartbeat has returned; otherwise the heartbeat commits afterwards and
    re-extends the lease that was just handed back, delaying recovery by a full lease period.
    """
    started = asyncio.Event()
    executions: list[str] = []
    active = 0
    max_active = 0

    async def idle_until_stopped(ctx: JobContext) -> None:
        nonlocal active, max_active
        executions.append(ctx.job.id)
        active += 1
        max_active = max(max_active, active)
        try:
            started.set()
            await asyncio.Event().wait()  # stays active until the worker cancels it
        finally:
            active -= 1

    registry = HandlerRegistry([JobType("t.idle", idle_until_stopped, RetryPolicy.RESUME)])
    job = registry.enqueue(queue, "t.idle")

    order: list[str] = []
    arm, inside, unblock, released = threading.Event(), threading.Event(), threading.Event(), threading.Event()
    real_heartbeat, real_release = queue.heartbeat, queue.release_lease

    def held_heartbeat(job_id, worker_id, **kwargs):
        if arm.is_set() and not inside.is_set():  # hold exactly one keeper heartbeat inside its thread
            inside.set()
            assert unblock.wait(30), "test never released the heartbeat"
            result = real_heartbeat(job_id, worker_id, **kwargs)
            order.append("heartbeat returned")
            return result
        return real_heartbeat(job_id, worker_id, **kwargs)

    def recorded_release(job_id, worker_id):
        order.append("release_lease")
        released.set()
        return real_release(job_id, worker_id)

    queue.heartbeat = held_heartbeat
    queue.release_lease = recorded_release
    work = JobRunner(queue, registry, layout, worker_id="w1", heartbeat_seconds=0.05, poll_seconds=0.05,
                     recover_seconds=60)
    stop = asyncio.Event()
    task = asyncio.create_task(work.run(stop))

    try:
        await asyncio.wait_for(started.wait(), 20)
        arm.set()
        assert await asyncio.to_thread(inside.wait, 20), "the keeper heartbeat never entered its thread"
        stop.set()  # shutdown while the heartbeat is definitely inside its thread

        # Event-driven check: the old code releases at once, without waiting for the heartbeat.
        released_early = await asyncio.to_thread(released.wait, 2.0)
        assert not released_early, f"release_lease ran while a heartbeat was still in flight: {order}"
        assert not task.done(), "shutdown finished while the heartbeat thread was still blocked"
        assert work.active_job_ids() == [job.id], "the job left _running before its lease was handed back"
    finally:
        unblock.set()  # always let the held thread finish, even when an assertion above failed
        stop.set()
        await asyncio.wait_for(task, timeout=30)

    assert order == ["heartbeat returned", "release_lease"]
    handed_back = queue.get(job.id)
    assert handed_back.status == "running" and handed_back.lease_owner == "w1"
    assert handed_back.lease_expires_at <= utc_now(), "the in-flight heartbeat re-extended the handed-back lease"

    outcomes = queue.recover_expired()  # the restart rule takes the job at once, under its RESUME policy
    assert [(outcome.job_id, outcome.status.value) for outcome in outcomes] == [(job.id, "queued")]
    assert queue.get(job.id).status == "queued"
    assert executions == [job.id] and max_active == 1  # one execution, never overlapping
