from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

import pytest
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import update

from app.db.engine import Database
from app.db.models import Job
from app.db.schema import ensure_database
from app.jobs.queue import JobQueue
from app.jobs.runtime import HandlerRegistry, JobContext, JobRunner, JobType, sha256_file
from app.jobs.states import RetryPolicy
from app.runtime.logging_setup import SecretRedactor


@pytest.fixture
def database(layout):
    ensure_database(layout.database_path)
    value = Database(layout.database_path)
    yield value
    value.dispose()


@pytest.fixture
def queue(database):
    return JobQueue(database, redactor=SecretRedactor(["s3cret-value-123"]), lease_seconds=3)


def make_runner(queue, registry, layout, worker_id="w1", **kwargs) -> JobRunner:
    options = {"heavy_slots": 1, "light_slots": 2, "heartbeat_seconds": 0.2, "poll_seconds": 0.05,
               "recover_seconds": 0.2}
    options.update(kwargs)
    return JobRunner(queue, registry, layout, worker_id=worker_id, **options)


async def run_until(runner: JobRunner, condition, timeout: float = 20.0) -> None:
    stop = asyncio.Event()
    task = asyncio.create_task(runner.run(stop))
    deadline = time.monotonic() + timeout
    try:
        while not await asyncio.to_thread(condition):
            assert time.monotonic() < deadline, "condition not reached"
            assert not task.done(), task.exception() if task.done() else None
            await asyncio.sleep(0.05)
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=30)


def finished(queue, job_id):
    return lambda: queue.get(job_id).status in ("succeeded", "failed", "cancelled", "needs_verification")


class FileResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file: str


async def test_steps_write_hashed_outputs_and_the_result_is_recorded(queue, layout):
    async def handler(ctx: JobContext):
        async def write(path):
            path.write_bytes(b"hello")
        out = await ctx.step("make", write, output="hello.txt")
        await ctx.progress(0.5, "half")
        await ctx.step("noop", lambda _p: asyncio.sleep(0))
        return FileResult(file=out.name)

    registry = HandlerRegistry([JobType("t.ok", handler, RetryPolicy.RESUME, result_model=FileResult)])
    job = registry.enqueue(queue, "t.ok")
    await run_until(make_runner(queue, registry, layout), finished(queue, job.id))
    done = queue.get(job.id)
    assert done.status == "succeeded" and done.result_json == '{"file": "hello.txt"}'
    step = queue.step(job.id, "make")
    target = layout.root / step.output_path
    assert target.read_bytes() == b"hello" and step.sha256 == sha256_file(target) and step.size_bytes == 5
    assert step.output_path == f"projects/_jobs/{job.id}/steps/hello.txt"
    assert not list(target.parent.glob("*.tmp-*"))


async def test_a_resumed_job_skips_verified_steps_and_reruns_changed_ones(queue, layout):
    calls: list[str] = []
    release = asyncio.Event()

    async def handler(ctx: JobContext):
        async def first(path):
            calls.append("first")
            path.write_bytes(b"one")

        async def second(path):
            calls.append("second")
            path.write_bytes(b"two")

        await ctx.step("first", first, output="1.bin")
        if not release.is_set():
            await asyncio.sleep(3600)  # stopped here by the worker shutdown below
        await ctx.step("second", second, output="2.bin")

    registry = HandlerRegistry([JobType("t.resume", handler, RetryPolicy.RESUME)])
    job = registry.enqueue(queue, "t.resume")
    await run_until(make_runner(queue, registry, layout), lambda: queue.step(job.id, "first") is not None
                    and queue.step(job.id, "first").status == "succeeded")
    # The graceful shutdown released the lease; the restart rule requeues the job.
    assert queue.get(job.id).status in ("running", "queued")
    release.set()
    await run_until(make_runner(queue, registry, layout, worker_id="w2"), finished(queue, job.id))
    assert queue.get(job.id).status == "succeeded" and queue.get(job.id).attempts == 2
    assert calls == ["first", "second"]

    # A changed output is detected and its step runs again on the next attempt of the same job
    # (put back in the queue directly; a user retry would create a new job with new steps).
    (layout.root / queue.step(job.id, "first").output_path).write_bytes(b"tampered")
    with queue.database.write() as session:
        session.execute(update(Job).where(Job.id == job.id).values(status="queued", attempts=0, finished_at=None))
    await run_until(make_runner(queue, registry, layout, worker_id="w3"), finished(queue, job.id))
    assert calls == ["first", "second", "first"]
    assert any("missing or changed" in line.message_redacted for line in queue.logs(job.id))


class CountResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    count: int = Field(ge=0)


async def test_malformed_handler_output_fails_the_job_and_the_worker_keeps_running(queue, layout, recwarn):
    async def malformed(ctx: JobContext):
        return CountResult.model_construct(count="not a number")  # right type, skips validation

    async def valid(ctx: JobContext):
        return CountResult(count=3)

    registry = HandlerRegistry([JobType("t.malformed", malformed, RetryPolicy.FAIL, result_model=CountResult),
                                JobType("t.valid", valid, RetryPolicy.FAIL, result_model=CountResult)])
    bad = registry.enqueue(queue, "t.malformed")
    runner = make_runner(queue, registry, layout)
    stop = asyncio.Event()
    task = asyncio.create_task(runner.run(stop))
    try:
        await run_until_done(task, finished(queue, bad.id))
        failed = queue.get(bad.id)
        assert failed.status == "failed" and failed.result_json is None
        assert failed.error_redacted == "handler returned an invalid CountResult (count)"
        assert "not a number" not in failed.error_redacted
        assert not [w for w in recwarn if "not a number" in str(w.message)]  # not even in a warning
        # The same worker is still alive and runs the next job.
        good = registry.enqueue(queue, "t.valid")
        await run_until_done(task, finished(queue, good.id))
        assert queue.get(good.id).status == "succeeded" and queue.get(good.id).result_json == '{"count": 3}'
        assert not task.done()
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=30)


async def run_until_done(task: asyncio.Task, condition, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while not await asyncio.to_thread(condition):
        assert time.monotonic() < deadline, "condition not reached"
        assert not task.done(), "the worker stopped"
        await asyncio.sleep(0.05)


async def test_handler_errors_fail_the_job_with_a_redacted_message(queue, layout):
    async def handler(ctx: JobContext):
        raise RuntimeError("could not connect with s3cret-value-123")

    registry = HandlerRegistry([JobType("t.fail", handler, RetryPolicy.RESUME)])
    job = registry.enqueue(queue, "t.fail")
    runner = make_runner(queue, registry, layout)
    await run_until(runner, finished(queue, job.id))
    failed = queue.get(job.id)
    assert failed.status == "failed" and "RuntimeError" in failed.error_redacted
    assert "s3cret" not in failed.error_redacted


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


CHILD = "import os,sys,time; open(sys.argv[1],'w').write(str(os.getpid())); time.sleep(120)"


async def test_cancelling_a_running_job_kills_its_child_process(queue, layout):
    async def handler(ctx: JobContext):
        await ctx.run_process(Path(sys.executable), ["-c", CHILD, str(ctx.directory / "child.pid")],
                              timeout_seconds=300, log_name="child.log")

    registry = HandlerRegistry([JobType("t.child", handler, RetryPolicy.RESUME, heavy=True)])
    job = registry.enqueue(queue, "t.child")
    pid_file = layout.root / "projects" / "_jobs" / job.id / "child.pid"

    def child_started_then_cancel() -> bool:
        if pid_file.is_file() and pid_file.read_text():
            queue.request_cancel(job.id)
            return True
        return False

    stop = asyncio.Event()
    runner = make_runner(queue, registry, layout)
    task = asyncio.create_task(runner.run(stop))
    try:
        deadline = time.monotonic() + 60
        while not await asyncio.to_thread(child_started_then_cancel):
            assert time.monotonic() < deadline
            await asyncio.sleep(0.05)
        pid = int(pid_file.read_text())
        while not await asyncio.to_thread(finished(queue, job.id)):
            assert time.monotonic() < deadline
            await asyncio.sleep(0.05)
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=30)
    assert queue.get(job.id).status == "cancelled"
    for _ in range(50):
        if not _pid_alive(pid):
            break
        await asyncio.sleep(0.1)
    assert not _pid_alive(pid), "the child process outlived the cancelled job"


async def test_a_worker_that_lost_its_lease_stops_and_records_nothing(queue, layout):
    stopped = asyncio.Event()

    async def handler(ctx: JobContext):
        try:
            await asyncio.sleep(3600)
        finally:
            stopped.set()

    registry = HandlerRegistry([JobType("t.lease", handler, RetryPolicy.RESUME)])
    job = registry.enqueue(queue, "t.lease")

    def steal() -> bool:
        current = queue.get(job.id)
        if current.status != "running":
            return False
        with queue.database.write() as session:
            session.execute(update(Job).where(Job.id == job.id).values(lease_owner="other-worker"))
        return True

    stop = asyncio.Event()
    task = asyncio.create_task(make_runner(queue, registry, layout, recover_seconds=3600).run(stop))
    try:
        while not await asyncio.to_thread(steal):
            await asyncio.sleep(0.05)
        await asyncio.wait_for(stopped.wait(), timeout=10)
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=30)
    after = queue.get(job.id)
    assert (after.status, after.lease_owner, after.finished_at) == ("running", "other-worker", None)


async def test_heavy_slots_limit_concurrency(queue, layout):
    active = 0
    peak = 0

    async def handler(ctx: JobContext):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.3)
        active -= 1

    registry = HandlerRegistry([JobType("t.heavy", handler, RetryPolicy.RESUME, heavy=True)])
    jobs = [registry.enqueue(queue, "t.heavy") for _ in range(3)]
    await run_until(make_runner(queue, registry, layout, heavy_slots=1),
                    lambda: all(queue.get(j.id).status == "succeeded" for j in jobs))
    assert peak == 1


async def test_light_jobs_run_in_parallel_up_to_their_slots(queue, layout):
    active = 0
    peak = 0

    async def handler(ctx: JobContext):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.5)
        active -= 1

    registry = HandlerRegistry([JobType("t.light", handler, RetryPolicy.RESUME)])
    jobs = [registry.enqueue(queue, "t.light") for _ in range(4)]
    await run_until(make_runner(queue, registry, layout, light_slots=2),
                    lambda: all(queue.get(j.id).status == "succeeded" for j in jobs))
    assert peak == 2


def test_registry_rejects_duplicates_and_lists_user_startable_types():
    async def handler(ctx):
        return None

    registry = HandlerRegistry([JobType("a", handler, RetryPolicy.FAIL, user_startable=True),
                                JobType("b", handler, RetryPolicy.FAIL, heavy=True)])
    with pytest.raises(ValueError):
        registry.register(JobType("a", handler, RetryPolicy.FAIL))
    assert [spec.name for spec in registry.user_startable()] == ["a"]
    assert registry.names(heavy=True) == ["b"] and registry.names(heavy=False) == ["a"]
