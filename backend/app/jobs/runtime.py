"""Job handlers and the worker's job runner.

A handler is an async function receiving a :class:`JobContext`. It splits its
work into named steps with :meth:`JobContext.step`; a step that already
succeeded and whose output file still matches its recorded SHA-256 is skipped
when an interrupted job resumes. Child processes run through
:class:`~app.runtime.process.ProcessSupervisor`, inside a Windows Job Object, so
cancelling the handler or losing the worker kills the whole child tree.

Nothing here deletes files: a step that is rerun writes a fresh staged file and
atomically replaces its own output.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.db.models import Job
from app.jobs.queue import JobQueue
from app.jobs.states import JobStatus, LogLevel, RetryPolicy
from app.runtime.atomic import atomic_promote_file, staged_path
from app.runtime.process import ProcessResult, ProcessSupervisor
from app.storage.paths import DataLayout

log = logging.getLogger("studio.jobs")

Handler = Callable[["JobContext"], Awaitable[dict[str, Any] | None]]


@dataclass(frozen=True)
class JobType:
    name: str
    handler: Handler
    retry_policy: RetryPolicy
    heavy: bool = False
    #: Whether the user may start this job type directly through the API.
    user_startable: bool = False
    max_attempts: int = 3
    description: str = ""


class HandlerRegistry:
    def __init__(self, types: Iterable[JobType] = ()) -> None:
        self._types: dict[str, JobType] = {}
        for job_type in types:
            self.register(job_type)

    def register(self, job_type: JobType) -> None:
        if job_type.name in self._types:
            raise ValueError(f"job type {job_type.name} is already registered")
        self._types[job_type.name] = job_type

    def get(self, name: str) -> JobType | None:
        return self._types.get(name)

    def names(self, *, heavy: bool) -> list[str]:
        return sorted(name for name, spec in self._types.items() if spec.heavy == heavy)

    def user_startable(self) -> list[JobType]:
        return sorted((spec for spec in self._types.values() if spec.user_startable), key=lambda spec: spec.name)

    def enqueue(self, queue: JobQueue, name: str, payload: dict[str, Any] | None = None, **kwargs: Any) -> Job:
        spec = self._types.get(name)
        if spec is None:
            raise KeyError(f"unknown job type {name}")
        return queue.enqueue(name, retry_policy=spec.retry_policy, max_attempts=spec.max_attempts,
                             payload=payload, **kwargs)


class JobCancelled(Exception):
    """Raised inside a handler when the user cancelled the job."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def job_directory(layout: DataLayout, job: Job) -> Path:
    owner = job.project_id or "_jobs"
    return layout.resolve_inside(f"projects/{owner}/{job.id}")


@dataclass
class _RunState:
    cancel_requested: bool = False
    lease_lost: bool = False
    shutting_down: bool = False


class JobContext:
    def __init__(
        self, job: Job, queue: JobQueue, layout: DataLayout, processes: ProcessSupervisor, worker_id: str,
        state: _RunState,
    ) -> None:
        self.job = job
        self.payload: dict[str, Any] = json.loads(job.payload_json)
        self.queue = queue
        self.layout = layout
        self.processes = processes
        self.worker_id = worker_id
        self._state = state
        self.directory = job_directory(layout, job)
        self.directory.mkdir(parents=True, exist_ok=True)

    async def log(self, message: str, level: LogLevel | str = LogLevel.INFO) -> None:
        await asyncio.to_thread(self.queue.log, self.job.id, level, message)

    async def progress(self, fraction: float, note: str | None = None) -> None:
        result = await asyncio.to_thread(self.queue.heartbeat, self.job.id, self.worker_id,
                                         progress=fraction, note=note)
        if not result.lease_ok:
            self._state.lease_lost = True
            raise asyncio.CancelledError
        if result.cancel_requested:
            self._state.cancel_requested = True
        self.check_cancelled()

    def check_cancelled(self) -> None:
        if self._state.cancel_requested:
            raise JobCancelled

    async def step(
        self, name: str, action: Callable[[Path | None], Awaitable[None]], *, output: str | None = None
    ) -> Path | None:
        """Run ``action`` once. With ``output``, ``action`` writes the given staged path, which is
        then flushed, hashed and atomically promoted to ``steps/<output>``."""
        self.check_cancelled()
        target = None
        if output is not None:
            target = self.layout.resolve_inside(f"{self._relative(self.directory)}/steps/{output}")
        previous = await asyncio.to_thread(self.queue.step, self.job.id, name)
        if previous is not None and previous.status == "succeeded":
            if target is None and previous.output_path is None:
                await self.log(f"step {name} already done; skipped")
                return None
            if target is not None and target.is_file() and previous.output_path == self._relative(target):
                if await asyncio.to_thread(sha256_file, target) == previous.sha256:
                    await self.log(f"step {name} already done and its output verified; skipped")
                    return target
            await self.log(f"step {name} output is missing or changed; running it again", LogLevel.WARNING)
        await asyncio.to_thread(self.queue.start_step, self.job.id, name)
        if target is None:
            await action(None)
            await asyncio.to_thread(self.queue.complete_step, self.job.id, name,
                                    output_path=None, sha256=None, size_bytes=None)
            return None
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = staged_path(target)
        await action(temporary)
        if not temporary.is_file():
            raise RuntimeError(f"step {name} did not write its output")
        await asyncio.to_thread(atomic_promote_file, temporary, target, validator=lambda _path: None)
        digest = await asyncio.to_thread(sha256_file, target)
        await asyncio.to_thread(self.queue.complete_step, self.job.id, name, output_path=self._relative(target),
                                sha256=digest, size_bytes=target.stat().st_size)
        return target

    async def run_process(
        self, executable: Path, args: Iterable[str | os.PathLike[str]], *, timeout_seconds: float, log_name: str,
    ) -> ProcessResult:
        """Run a child process in this job's folder; its output goes to ``logs/<log_name>``."""
        self.check_cancelled()
        log_path = self.directory / "logs" / log_name
        await self.log(f"running {Path(executable).name} (output in {self._relative(log_path)})")
        result = await self.processes.run(
            executable, args, cwd=self.directory, workspace_root=self.directory, log_path=log_path,
            timeout_seconds=timeout_seconds,
        )
        await self.log(f"{Path(executable).name} exited with code {result.returncode} in {result.elapsed_seconds:.1f}s")
        return result

    def _relative(self, path: Path) -> str:
        return path.resolve().relative_to(self.layout.root).as_posix()


@dataclass
class _Running:
    job: Job
    heavy: bool
    task: asyncio.Task[None]
    state: _RunState = field(default_factory=_RunState)


class JobRunner:
    """Claims jobs into heavy/light slots, keeps their leases alive and records their outcome."""

    def __init__(
        self,
        queue: JobQueue,
        registry: HandlerRegistry,
        layout: DataLayout,
        *,
        worker_id: str,
        heavy_slots: int = 1,
        light_slots: int = 2,
        heartbeat_seconds: float = 15.0,
        poll_seconds: float = 0.5,
        recover_seconds: float = 30.0,
    ) -> None:
        self.queue = queue
        self.registry = registry
        self.layout = layout
        self.worker_id = worker_id
        self.slots = {True: heavy_slots, False: light_slots}
        self.heartbeat_seconds = heartbeat_seconds
        self.poll_seconds = poll_seconds
        self.recover_seconds = recover_seconds
        self.processes = ProcessSupervisor()
        self._running: dict[str, _Running] = {}

    async def run(self, stop: asyncio.Event) -> None:
        loop = asyncio.get_running_loop()
        next_recovery = 0.0
        try:
            while not stop.is_set():
                if loop.time() >= next_recovery:
                    for outcome in await asyncio.to_thread(self.queue.recover_expired):
                        log.warning("job %s was interrupted; now %s", outcome.job_id, outcome.status.value)
                    next_recovery = loop.time() + self.recover_seconds
                await self._fill_slots()
                try:
                    await asyncio.wait_for(stop.wait(), timeout=self.poll_seconds)
                except TimeoutError:
                    pass
        finally:
            await self._shutdown()

    async def _fill_slots(self) -> None:
        for heavy in (True, False):
            types = self.registry.names(heavy=heavy)
            while types and sum(1 for item in self._running.values() if item.heavy == heavy) < self.slots[heavy]:
                job = await asyncio.to_thread(self.queue.claim, self.worker_id, types=types)
                if job is None:
                    break
                running = _Running(job, heavy, task=None)  # type: ignore[arg-type]
                running.task = asyncio.create_task(self._execute(running), name=f"job-{job.id}")
                self._running[job.id] = running

    async def _execute(self, running: _Running) -> None:
        job, state = running.job, running.state
        spec = self.registry.get(job.type)
        try:
            if spec is None:  # cannot happen: only registered types are claimed
                await asyncio.to_thread(self.queue.finish, job.id, self.worker_id, JobStatus.FAILED,
                                        error=f"no handler for job type {job.type}")
                return
            context = JobContext(job, self.queue, self.layout, self.processes, self.worker_id, state)
            handler = asyncio.create_task(spec.handler(context))
            keeper = asyncio.create_task(self._keep_lease(job, handler, state))
            try:
                result = await handler
            except JobCancelled:
                await self._finish(job, JobStatus.CANCELLED, error="cancelled by the user")
            except asyncio.CancelledError:
                if state.lease_lost:
                    log.warning("job %s: lease lost; stopped without recording an outcome", job.id)
                elif state.cancel_requested:
                    await self._finish(job, JobStatus.CANCELLED, error="cancelled by the user")
                elif state.shutting_down:
                    await asyncio.to_thread(self.queue.release_lease, job.id, self.worker_id)
                else:
                    raise
            except Exception as exc:  # the handler failed: record it, never crash the worker
                log.exception("job %s failed", job.id)
                await self._finish(job, JobStatus.FAILED, error=f"{type(exc).__name__}: {exc}")
            else:
                await self._finish(job, JobStatus.SUCCEEDED, result=result)
            finally:
                keeper.cancel()
                await asyncio.gather(keeper, return_exceptions=True)
        finally:
            self._running.pop(job.id, None)

    async def _finish(self, job: Job, status: JobStatus, *, result: dict[str, Any] | None = None,
                      error: str | None = None) -> None:
        if not await asyncio.to_thread(self.queue.finish, job.id, self.worker_id, status, result=result, error=error):
            log.warning("job %s: lease was lost before its %s outcome could be recorded", job.id, status.value)

    async def _keep_lease(self, job: Job, handler: asyncio.Task[Any], state: _RunState) -> None:
        while not handler.done():
            await asyncio.sleep(self.heartbeat_seconds)
            result = await asyncio.to_thread(self.queue.heartbeat, job.id, self.worker_id)
            if not result.lease_ok:
                state.lease_lost = True
                handler.cancel()
                return
            if result.cancel_requested and not state.cancel_requested:
                state.cancel_requested = True
                handler.cancel()
                return

    async def _shutdown(self) -> None:
        running = list(self._running.values())
        for item in running:
            item.state.shutting_down = True
            item.task.cancel()
        await asyncio.gather(*(item.task for item in running), return_exceptions=True)
        await self.processes.close()
