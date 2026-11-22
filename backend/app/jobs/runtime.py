"""Job handlers and the worker's job runner.

A handler is an async function receiving a :class:`JobContext`. It splits its
work into named steps with :meth:`JobContext.step` (output written inside the
job folder) or :meth:`JobContext.artifact_step` (an artifact elsewhere under the
data root, such as a backup). A step that already succeeded and whose recorded
output still matches its SHA-256 is skipped when an interrupted job resumes.

Cancellation semantics. Work running in a thread cannot be interrupted, so it is
never abandoned: :meth:`JobContext.run_blocking` (and every queue call the
runtime makes, through :func:`run_owned_thread`) waits for its thread to finish
even when the job is cancelled or the worker shuts down. A cancellation that
arrives meanwhile is deferred to the next check point, at the latest the end of
the current step, so the step in flight is recorded truthfully, the job reaches
``cancelled`` only after the side effect has completed, the worker slot stays
occupied and the lease keeps being renewed until then, and a retry can never
overlap the unfinished operation. Child processes are interruptible: they run
through :class:`~app.runtime.process.ProcessSupervisor` inside a Windows Job
Object and are killed when the handler is cancelled or the worker dies.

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
from typing import TYPE_CHECKING, Any, TypeVar

from pydantic import BaseModel, ValidationError

from app.db.models import Job
from app.jobs.queue import JobQueue
from app.jobs.states import JobStatus, LogLevel, RetryPolicy
from app.runtime.atomic import atomic_promote_file, staged_path
from app.runtime.process import ProcessResult, ProcessSupervisor
from app.storage.paths import DataLayout

if TYPE_CHECKING:
    from app.ai.adapters.base import ModelGateway

log = logging.getLogger("studio.jobs")

Handler = Callable[["JobContext"], Awaitable[BaseModel | None]]
_T = TypeVar("_T")


class NoInput(BaseModel):
    """Payload model for job types that take no input; any field is rejected."""

    model_config = {"extra": "forbid"}


class NoResult(BaseModel):
    """Result model for job types that report nothing; a handler may return ``None``."""

    model_config = {"extra": "forbid"}


@dataclass(frozen=True)
class JobType:
    name: str
    handler: Handler
    retry_policy: RetryPolicy
    #: Strict model of the job's input; unknown fields are rejected (``extra="forbid"``).
    payload_model: type[BaseModel] = NoInput
    #: Strict model of the job's result; a handler returning anything else fails the job.
    result_model: type[BaseModel] = NoResult
    heavy: bool = False
    #: Whether the user may start this job type directly through the API.
    user_startable: bool = False
    max_attempts: int = 3
    description: str = ""


class InvalidJobInputError(ValueError):
    """The payload does not match the job type's input model."""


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

    def validate_payload(self, name: str, payload: dict[str, Any] | None) -> dict[str, Any]:
        """The payload as validated by the job type's strict model (defaults filled in)."""
        spec = self._types.get(name)
        if spec is None:
            raise KeyError(f"unknown job type {name}")
        try:
            model = spec.payload_model.model_validate(payload or {})
        except ValidationError as exc:
            # Report field locations and problem kinds only, never the submitted values.
            problems = "; ".join(f"{'.'.join(str(p) for p in error['loc']) or 'payload'}: {error['type']}"
                                 for error in exc.errors())
            raise InvalidJobInputError(f"invalid input for {name}: {problems}") from None
        return model.model_dump(mode="json")

    def enqueue(self, queue: JobQueue, name: str, payload: dict[str, Any] | None = None, **kwargs: Any) -> Job:
        spec = self._types.get(name)
        if spec is None:
            raise KeyError(f"unknown job type {name}")
        return queue.enqueue(name, retry_policy=spec.retry_policy, max_attempts=spec.max_attempts,
                             payload=self.validate_payload(name, payload), **kwargs)

    def enqueue_in(self, session: Any, queue: JobQueue, name: str, payload: dict[str, Any] | None = None,
                   **kwargs: Any) -> Job:
        """:meth:`enqueue` inside the caller's write transaction (``JobQueue.enqueue_in``); same validation."""
        spec = self._types.get(name)
        if spec is None:
            raise KeyError(f"unknown job type {name}")
        return queue.enqueue_in(session, name, retry_policy=spec.retry_policy, max_attempts=spec.max_attempts,
                                payload=self.validate_payload(name, payload), **kwargs)


class JobCancelled(Exception):
    """Raised inside a handler when the user cancelled the job."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


async def run_owned_thread(fn: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
    """Run ``fn`` in a thread and always wait for it to finish.

    If the awaiting task is cancelled meanwhile, the thread keeps running (it cannot be
    interrupted); this waits for it and then re-raises the cancellation, so no caller ever
    proceeds while the thread can still change data.
    """
    task = asyncio.ensure_future(asyncio.to_thread(fn, *args, **kwargs))
    cancelled = False
    while True:
        try:
            result = await asyncio.shield(task)
            break
        except asyncio.CancelledError:
            if task.done():
                raise
            cancelled = True
            _uncancel_current_task()
    if cancelled:
        raise asyncio.CancelledError
    return result


def _uncancel_current_task() -> None:
    current = asyncio.current_task()
    if current is not None:
        while current.cancelling():
            current.uncancel()


def job_directory(layout: DataLayout, job: Job) -> Path:
    owner = job.project_id or "_jobs"
    return layout.resolve_inside(f"projects/{owner}/{job.id}")


@dataclass
class _RunState:
    cancel_requested: bool = False
    lease_lost: bool = False
    shutting_down: bool = False
    #: Non-cancellable thread operations currently running for this job.
    blocking_operations: int = 0
    #: Set when a stop request had to wait for a non-cancellable operation.
    cancellation_deferred: bool = False

    @property
    def stop_reason(self) -> str | None:
        if self.lease_lost:
            return "lease_lost"
        if self.shutting_down:
            return "shutdown"
        if self.cancel_requested:
            return "cancelled"
        return None


class JobContext:
    def __init__(
        self, job: Job, queue: JobQueue, layout: DataLayout, processes: ProcessSupervisor, worker_id: str,
        state: _RunState, ai_gateway: ModelGateway | None = None,
    ) -> None:
        self.job = job
        self.payload: dict[str, Any] = json.loads(job.payload_json)
        self.queue = queue
        self.layout = layout
        self.processes = processes
        self.worker_id = worker_id
        #: Shared provider-independent gateway, available to future AI job handlers.
        self.ai_gateway = ai_gateway
        self._state = state
        self.directory = job_directory(layout, job)
        self.directory.mkdir(parents=True, exist_ok=True)

    async def log(self, message: str, level: LogLevel | str = LogLevel.INFO) -> None:
        await run_owned_thread(self.queue.log, self.job.id, level, message)

    async def progress(self, fraction: float, note: str | None = None) -> None:
        result = await run_owned_thread(self.queue.heartbeat, self.job.id, self.worker_id,
                                        progress=fraction, note=note)
        if not result.lease_ok:
            self._state.lease_lost = True
        elif result.cancel_requested:
            self._state.cancel_requested = True
        self.check_cancelled()

    def check_cancelled(self) -> None:
        """Stop here if the job was cancelled, its lease was lost or the worker is shutting down."""
        reason = self._state.stop_reason
        if reason == "cancelled":
            raise JobCancelled
        if reason is not None:
            raise asyncio.CancelledError

    async def run_blocking(self, fn: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
        """Run a side-effecting, non-interruptible operation in a thread.

        The operation always runs to completion. A stop request (user cancel, worker shutdown or
        lost lease) that arrives meanwhile is deferred: this returns the operation's result
        normally and the job stops at the next :meth:`check_cancelled`, at the latest when the
        current step ends, after its outcome has been recorded.
        """
        state = self._state
        state.blocking_operations += 1
        task = asyncio.ensure_future(asyncio.to_thread(fn, *args, **kwargs))
        try:
            while True:
                try:
                    return await asyncio.shield(task)
                except asyncio.CancelledError:
                    if task.done():
                        raise
                    _uncancel_current_task()
                    if not state.cancellation_deferred:
                        state.cancellation_deferred = True
                        await run_owned_thread(
                            self.queue.log, self.job.id, LogLevel.WARNING,
                            "stop requested; waiting for the running operation to finish safely")
        finally:
            state.blocking_operations -= 1

    async def step(
        self, name: str, action: Callable[[Path | None], Awaitable[None]], *, output: str | None = None
    ) -> Path | None:
        """Run ``action`` once. With ``output``, ``action`` writes the given staged path, which is
        then flushed, hashed and atomically promoted to ``steps/<output>``."""
        self.check_cancelled()
        target = None
        if output is not None:
            target = self.layout.resolve_inside(f"{self._relative(self.directory)}/steps/{output}")
        previous = await run_owned_thread(self.queue.step, self.job.id, name)
        if previous is not None and previous.status == "succeeded":
            if target is None and previous.output_path is None:
                await self.log(f"step {name} already done; skipped")
                return None
            if target is not None and target.is_file() and previous.output_path == self._relative(target):
                if await run_owned_thread(sha256_file, target) == previous.sha256:
                    await self.log(f"step {name} already done and its output verified; skipped")
                    return target
            await self.log(f"step {name} output is missing or changed; running it again", LogLevel.WARNING)
        await run_owned_thread(self.queue.start_step, self.job.id, name)
        if target is None:
            await action(None)
            await run_owned_thread(self.queue.complete_step, self.job.id, name,
                                   output_path=None, sha256=None, size_bytes=None)
            self.check_cancelled()
            return None
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = staged_path(target)
        await action(temporary)
        if not temporary.is_file():
            raise RuntimeError(f"step {name} did not write its output")
        await run_owned_thread(atomic_promote_file, temporary, target, validator=lambda _path: None)
        digest = await run_owned_thread(sha256_file, target)
        await run_owned_thread(self.queue.complete_step, self.job.id, name, output_path=self._relative(target),
                               sha256=digest, size_bytes=target.stat().st_size)
        self.check_cancelled()
        return target

    async def artifact_step(
        self, name: str, produce: Callable[[], Awaitable[Path]], *, verify: Callable[[Path], None] | None = None,
    ) -> tuple[Path, str, int, bool]:
        """A step whose output is a file elsewhere under the data root (e.g. a backup).

        ``produce`` creates the artifact and returns its path. The path (relative to the data
        root), SHA-256 and size are stored with the step. On resume the recorded artifact is
        reused only if it still exists, its hash matches and ``verify`` (if given) accepts it;
        otherwise the step runs again, so a missing or corrupted artifact is never accepted.
        Returns ``(path, sha256, size_bytes, reused)``.
        """
        self.check_cancelled()
        previous = await run_owned_thread(self.queue.step, self.job.id, name)
        if previous is not None and previous.status == "succeeded" and previous.output_path:
            recorded = self.layout.resolve_inside(previous.output_path)
            problem = await run_owned_thread(_artifact_problem, recorded, previous.sha256, verify)
            if problem is None:
                await self.log(f"step {name} already done and its artifact verified; skipped")
                return recorded, str(previous.sha256), int(previous.size_bytes or 0), True
            await self.log(f"step {name}: recorded artifact {previous.output_path} {problem}; running it again",
                           LogLevel.WARNING)
        await run_owned_thread(self.queue.start_step, self.job.id, name)
        artifact = await produce()
        relative = self._relative(artifact)
        digest = await run_owned_thread(sha256_file, artifact)
        size = artifact.stat().st_size
        await run_owned_thread(self.queue.complete_step, self.job.id, name, output_path=relative, sha256=digest,
                               size_bytes=size)
        self.check_cancelled()
        return artifact, digest, size, False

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


def _artifact_problem(path: Path, sha256: str | None, verify: Callable[[Path], None] | None) -> str | None:
    if not path.is_file():
        return "is missing"
    if sha256_file(path) != sha256:
        return "does not match its recorded SHA-256"
    if verify is not None:
        try:
            verify(path)
        except Exception as exc:  # any verification failure means the artifact is not reusable
            return f"failed verification ({type(exc).__name__})"
    return None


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
        ai_gateway: ModelGateway | None = None,
    ) -> None:
        self.queue = queue
        self.registry = registry
        self.layout = layout
        self.worker_id = worker_id
        self.slots = {True: heavy_slots, False: light_slots}
        self.heartbeat_seconds = heartbeat_seconds
        self.poll_seconds = poll_seconds
        self.recover_seconds = recover_seconds
        self.ai_gateway = ai_gateway
        self.processes = ProcessSupervisor()
        self._running: dict[str, _Running] = {}

    def active_job_ids(self) -> list[str]:
        """Jobs this runner still owns; a slot is held until the job's work has fully stopped."""
        return sorted(self._running)

    async def run(self, stop: asyncio.Event) -> None:
        loop = asyncio.get_running_loop()
        next_recovery = 0.0
        try:
            while not stop.is_set():
                if loop.time() >= next_recovery:
                    for outcome in await run_owned_thread(self.queue.recover_expired):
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
                job = await run_owned_thread(self.queue.claim, self.worker_id, types=types)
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
                await self._finish(job, JobStatus.FAILED, error=f"no handler for job type {job.type}")
                return
            context = JobContext(
                job, self.queue, self.layout, self.processes, self.worker_id, state, self.ai_gateway,
            )
            handler = asyncio.create_task(spec.handler(context))
            keeper = asyncio.create_task(self._keep_lease(job, handler, state))
            # A shutdown hands the lease back only after the keeper has fully stopped: a heartbeat
            # already running in its thread cannot be interrupted and would otherwise commit after
            # ``release_lease`` and extend the lease that was just handed back.
            release_after_keeper = False
            try:
                result = await handler
            except JobCancelled:
                await self._finish(job, JobStatus.CANCELLED, error="cancelled by the user")
            except asyncio.CancelledError:
                if state.lease_lost:
                    log.warning("job %s: lease lost; stopped without recording an outcome", job.id)
                elif state.shutting_down:
                    release_after_keeper = True
                elif state.cancel_requested:
                    await self._finish(job, JobStatus.CANCELLED, error="cancelled by the user")
                else:
                    raise
            except Exception as exc:  # the handler failed: record it, never crash the worker
                log.exception("job %s failed", job.id)
                await self._finish(job, JobStatus.FAILED, error=f"{type(exc).__name__}: {exc}")
            else:
                if state.stop_reason == "cancelled":  # the handler finished its last step after a deferred cancel
                    await self._finish(job, JobStatus.CANCELLED, error="cancelled by the user")
                elif state.stop_reason == "shutdown":
                    release_after_keeper = True
                elif state.stop_reason is None:
                    await self._finish_success(job, spec, result)
            finally:
                keeper.cancel()
                # Waits for the keeper task, which waits for any in-flight heartbeat thread.
                await asyncio.gather(keeper, return_exceptions=True)
                if release_after_keeper:
                    await run_owned_thread(self.queue.release_lease, job.id, self.worker_id)
        finally:
            self._running.pop(job.id, None)

    async def _finish_success(self, job: Job, spec: JobType, result: Any) -> None:
        if result is None and spec.result_model is NoResult:
            result = NoResult()
        if not isinstance(result, spec.result_model):
            await self._finish(job, JobStatus.FAILED,
                               error=f"handler returned {type(result).__name__}, expected {spec.result_model.__name__}")
            return
        # Revalidate what will be stored: an instance of the right type can still be invalid if it
        # was built with ``model_construct``/``model_copy(update=...)`` or mutated after construction.
        # Serializer warnings are off: they would print the malformed value to stderr.
        try:
            checked = spec.result_model.model_validate(result.model_dump(mode="json", warnings=False))
        except ValidationError as exc:
            fields = ", ".join(sorted({".".join(str(part) for part in error["loc"]) or "result"
                                       for error in exc.errors()}))
            await self._finish(job, JobStatus.FAILED,
                               error=f"handler returned an invalid {spec.result_model.__name__} ({fields})")
            return
        await self._finish(job, JobStatus.SUCCEEDED, result=checked.model_dump(mode="json"))

    async def _finish(self, job: Job, status: JobStatus, *, result: dict[str, Any] | None = None,
                      error: str | None = None) -> None:
        if not await run_owned_thread(self.queue.finish, job.id, self.worker_id, status, result=result, error=error):
            log.warning("job %s: lease was lost before its %s outcome could be recorded", job.id, status.value)

    async def _keep_lease(self, job: Job, handler: asyncio.Task[Any], state: _RunState) -> None:
        """Renew the lease until the handler has actually finished.

        A stop request cancels the handler once, but renewal continues while it winds down (for
        example a non-cancellable operation finishing), so the restart rule never hands the job
        to another attempt while this one can still change data.
        """
        while not handler.done():
            await asyncio.sleep(self.heartbeat_seconds)
            if handler.done():
                return
            result = await run_owned_thread(self.queue.heartbeat, job.id, self.worker_id)
            if not result.lease_ok:
                if not state.lease_lost:
                    state.lease_lost = True
                    handler.cancel()
                return
            if result.cancel_requested and not state.cancel_requested:
                state.cancel_requested = True
                handler.cancel()

    async def _shutdown(self) -> None:
        """Stop every job and wait until each has really stopped, including thread work."""
        running = list(self._running.values())
        for item in running:
            item.state.shutting_down = True
            item.task.cancel()
        await asyncio.gather(*(item.task for item in running), return_exceptions=True)
        await self.processes.close()
