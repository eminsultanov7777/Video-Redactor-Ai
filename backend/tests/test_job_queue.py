from __future__ import annotations

import multiprocessing
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.db.engine import Database
from app.db.schema import ensure_database
from app.jobs.queue import JobQueue, JobStateError, UnsafePayloadError
from app.jobs.states import TRANSITIONS, InvalidJobTransitionError, JobStatus, require_transition
from app.runtime.logging_setup import SecretRedactor


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def database(layout):
    ensure_database(layout.database_path)
    value = Database(layout.database_path)
    yield value
    value.dispose()


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def queue(database, clock):
    return JobQueue(database, clock=clock, redactor=SecretRedactor(["s3cret-value-123"]), lease_seconds=60,
                    max_log_lines=20)


def test_transition_table_is_closed():
    statuses = list(JobStatus)
    for source in statuses:
        for target in statuses:
            if (source, target) in TRANSITIONS:
                require_transition(source, target)
            else:
                with pytest.raises(InvalidJobTransitionError):
                    require_transition(source, target)
    assert not any(source in (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED) for source, _ in TRANSITIONS)


def test_claim_takes_priority_then_age_and_only_requested_types(queue, clock):
    low = queue.enqueue("a", retry_policy="resume", priority=200)
    clock.advance(1)
    high = queue.enqueue("a", retry_policy="resume", priority=10)
    other = queue.enqueue("b", retry_policy="resume", priority=0)
    assert queue.claim("w", types=["a"]).id == high.id
    assert queue.claim("w", types=["a"]).id == low.id
    assert queue.claim("w", types=["a"]) is None
    job = queue.claim("w", types=["b"])
    assert job.id == other.id and job.status == "running" and job.attempts == 1 and job.lease_owner == "w"
    assert job.lease_expires_at == clock.now + timedelta(seconds=60)


def test_finish_requires_the_lease(queue):
    job = queue.enqueue("a", retry_policy="fail")
    queue.claim("w1", types=["a"])
    assert queue.finish(job.id, "w2", "succeeded") is False
    assert queue.finish(job.id, "w1", "succeeded", result={"ok": True}) is True
    done = queue.get(job.id)
    assert (done.status, done.progress, done.lease_owner) == ("succeeded", 1.0, None)
    assert queue.finish(job.id, "w1", "failed") is False


def test_worker_cannot_declare_interruption(queue):
    job = queue.enqueue("a", retry_policy="fail")
    queue.claim("w", types=["a"])
    with pytest.raises(JobStateError):
        queue.finish(job.id, "w", "interrupted")


def test_heartbeat_extends_the_lease_and_reports_cancellation(queue, clock):
    job = queue.enqueue("a", retry_policy="resume")
    queue.claim("w", types=["a"])
    clock.advance(30)
    beat = queue.heartbeat(job.id, "w", progress=0.5, note="halfway")
    assert beat.lease_ok and not beat.cancel_requested
    assert queue.get(job.id).lease_expires_at == clock.now + timedelta(seconds=60)
    queue.request_cancel(job.id)
    assert queue.heartbeat(job.id, "w").cancel_requested is True
    assert queue.heartbeat(job.id, "someone-else").lease_ok is False


@pytest.mark.parametrize(
    "policy, attempts_used, expected",
    [("resume", 1, "queued"), ("resume", 3, "failed"), ("fail", 1, "failed"), ("verify", 1, "needs_verification")],
)
def test_restart_rule_follows_the_retry_policy(queue, clock, policy, attempts_used, expected):
    job = queue.enqueue("a", retry_policy=policy, max_attempts=3)
    for _ in range(attempts_used):
        queue.claim("dead-worker", types=["a"])
        if attempts_used > 1 and queue.get(job.id).attempts < attempts_used:
            clock.advance(61)
            queue.recover_expired()
    clock.advance(59)
    assert queue.recover_expired() == []  # lease still valid
    clock.advance(2)
    (outcome,) = queue.recover_expired()
    assert outcome.status.value == expected
    after = queue.get(job.id)
    assert after.status == expected and after.lease_owner is None
    assert any("interrupted" in line.message_redacted for line in queue.logs(job.id))
    if expected == "queued":
        assert queue.claim("new-worker", types=["a"]).attempts == attempts_used + 1


def test_a_recovered_job_cannot_be_finished_by_its_old_worker(queue, clock):
    job = queue.enqueue("a", retry_policy="resume")
    queue.claim("old", types=["a"])
    clock.advance(61)
    queue.recover_expired()
    queue.claim("new", types=["a"])
    assert queue.heartbeat(job.id, "old").lease_ok is False
    assert queue.finish(job.id, "old", "succeeded") is False
    assert queue.finish(job.id, "new", "succeeded") is True


def test_cancel_queued_is_immediate_and_running_is_requested(queue):
    queued = queue.enqueue("a", retry_policy="resume")
    assert queue.request_cancel(queued.id).status == "cancelled"
    assert queue.claim("w", types=["a"]) is None
    running = queue.enqueue("a", retry_policy="resume")
    queue.claim("w", types=["a"])
    after = queue.request_cancel(running.id)
    assert after.status == "running" and after.cancel_requested == 1
    assert queue.finish(running.id, "w", "cancelled")
    assert queue.request_cancel(running.id).status == "cancelled"


def test_interrupted_job_with_cancel_request_ends_cancelled(queue, clock):
    job = queue.enqueue("a", retry_policy="resume")
    queue.claim("w", types=["a"])
    queue.request_cancel(job.id)
    clock.advance(61)
    assert [r.status.value for r in queue.recover_expired()] == ["cancelled"]


def test_retry_creates_a_linked_new_job_only_for_failed_or_cancelled(queue):
    job = queue.enqueue("a", retry_policy="fail", payload={"x": 1})
    with pytest.raises(JobStateError):
        queue.retry(job.id)
    queue.claim("w", types=["a"])
    queue.finish(job.id, "w", "failed", error="boom")
    again = queue.retry(job.id)
    assert again.id != job.id and again.retry_of == job.id and again.payload_json == '{"x": 1}'
    assert queue.get(job.id).status == "failed"


def test_needs_verification_is_never_retried(queue, clock):
    job = queue.enqueue("upload", retry_policy="verify")
    queue.claim("w", types=["upload"])
    clock.advance(61)
    queue.recover_expired()
    with pytest.raises(JobStateError):
        queue.retry(job.id)
    assert queue.claim("w", types=["upload"]) is None


def test_idempotency_key_returns_the_existing_job(queue):
    first = queue.enqueue("a", retry_policy="resume", idempotency_key="k1")
    assert queue.enqueue("a", retry_policy="resume", idempotency_key="k1").id == first.id


@pytest.mark.parametrize("payload", [{"api_key": "x"}, {"nested": {"Password": "x"}}, {"items": [{"token": "x"}]}])
def test_secret_named_payload_keys_are_refused(queue, payload):
    with pytest.raises(UnsafePayloadError):
        queue.enqueue("a", retry_policy="resume", payload=payload)


def test_logs_are_redacted_truncated_and_capped(queue):
    job = queue.enqueue("a", retry_policy="resume")
    queue.log(job.id, "info", "using s3cret-value-123 and Bearer abcdef123456")
    queue.log(job.id, "info", "x" * 10_000)
    for index in range(40):
        queue.log(job.id, "info", f"line {index}")
    lines = queue.logs(job.id)
    text = "\n".join(line.message_redacted for line in lines)
    assert "s3cret-value-123" not in text and "abcdef123456" not in text and "[REDACTED]" in text
    assert max(len(line.message_redacted) for line in lines) <= 4096
    assert len(lines) == 21 and lines[-1].message_redacted.startswith("[log truncated")
    assert [line.id for line in queue.logs(job.id, after=lines[5].id)] == [line.id for line in lines[6:]]


def test_errors_and_progress_notes_are_redacted(queue):
    job = queue.enqueue("a", retry_policy="fail")
    queue.claim("w", types=["a"])
    queue.heartbeat(job.id, "w", note="key s3cret-value-123")
    assert "s3cret" not in queue.get(job.id).progress_note
    queue.finish(job.id, "w", "failed", error="failed with s3cret-value-123")
    assert "s3cret" not in queue.get(job.id).error_redacted


def test_steps_record_outputs(queue):
    job = queue.enqueue("a", retry_policy="resume")
    queue.start_step(job.id, "render")
    assert queue.step(job.id, "render").status == "running"
    queue.complete_step(job.id, "render", output_path="projects/x/out.bin", sha256="a" * 64, size_bytes=3)
    step = queue.step(job.id, "render")
    assert (step.status, step.output_path, step.size_bytes) == ("succeeded", "projects/x/out.bin", 3)
    queue.start_step(job.id, "render")  # rerun clears the previous output record
    assert queue.step(job.id, "render").sha256 is None


def test_counts_for_the_dashboard(queue, clock):
    queue.enqueue("a", retry_policy="resume")
    failed = queue.enqueue("b", retry_policy="fail")
    queue.claim("w", types=["b"])
    queue.finish(failed.id, "w", "failed")
    counts = queue.counts(failed_since=clock.now - timedelta(hours=24))
    assert counts == {"running": 0, "queued": 1, "needs_verification": 0, "failed_recent": 1}
    assert queue.counts(failed_since=clock.now + timedelta(seconds=1))["failed_recent"] == 0


def _claim_loop(db_path: str, marker_dir: str, worker: str, start_event) -> None:
    database = Database(Path(db_path))
    queue = JobQueue(database)
    start_event.wait(30)
    idle_since = time.monotonic()
    while time.monotonic() - idle_since < 2.0:
        job = queue.claim(worker, types=["count"])
        if job is None:
            time.sleep(0.01)
            continue
        idle_since = time.monotonic()
        with open(Path(marker_dir) / f"{job.id}.runs", "a", encoding="utf-8") as handle:
            handle.write(worker + "\n")
        assert queue.finish(job.id, worker, "succeeded")
    database.dispose()


def test_four_processes_claim_fifty_jobs_exactly_once(queue, layout, tmp_path):
    jobs = [queue.enqueue("count", retry_policy="resume") for _ in range(50)]
    markers = tmp_path / "markers"
    markers.mkdir()
    context = multiprocessing.get_context("spawn")
    start = context.Event()
    processes = [
        context.Process(target=_claim_loop, args=(str(layout.database_path), str(markers), f"w{n}", start))
        for n in range(4)
    ]
    for process in processes:
        process.start()
    start.set()
    for process in processes:
        process.join(timeout=120)
    assert [process.exitcode for process in processes] == [0, 0, 0, 0]
    for job in jobs:
        runs = (markers / f"{job.id}.runs").read_text(encoding="utf-8").split()
        assert len(runs) == 1, (job.id, runs)
        stored = queue.get(job.id)
        assert stored.status == "succeeded" and stored.attempts == 1
    workers_used = {(markers / f"{job.id}.runs").read_text(encoding="utf-8").strip() for job in jobs}
    assert len(workers_used) >= 2, "the race was not exercised by more than one process"
