from __future__ import annotations

import json

import pytest

from app.config import Settings
from app.db.backup import verify_backup
from app.db.engine import Database
from app.db.schema import ensure_database
from app.jobs.catalog import default_registry
from app.jobs.queue import JobQueue
from tests.test_job_runtime import finished, make_runner, run_until


@pytest.fixture
def database(layout):
    ensure_database(layout.database_path)
    value = Database(layout.database_path)
    yield value
    value.dispose()


@pytest.fixture
def queue(database):
    return JobQueue(database, lease_seconds=3)


def test_demo_types_are_registered_only_when_enabled(settings):
    assert [t.name for t in default_registry(settings).user_startable()] == ["system.backup"]
    enabled = Settings(data_root=settings.data_root, enable_demo_jobs=True)
    assert [t.name for t in default_registry(enabled).user_startable()] == [
        "demo.no_retry", "demo.steps", "demo.verify", "system.backup"]


async def test_backup_job_writes_a_verified_backup(queue, layout, settings):
    registry = default_registry(settings)
    job = registry.enqueue(queue, "system.backup")
    await run_until(make_runner(queue, registry, layout), finished(queue, job.id))
    done = queue.get(job.id)
    assert done.status == "succeeded", done.error_redacted
    result = json.loads(done.result_json)
    assert result["revision"] == "0002" and result["path"].startswith("backups/")
    assert verify_backup(layout.root / result["path"]).sha256 == result["sha256"]


async def test_backup_job_rejects_unexpected_input(queue, layout, settings):
    registry = default_registry(settings)
    job = registry.enqueue(queue, "system.backup", {"target": "elsewhere"})
    await run_until(make_runner(queue, registry, layout), finished(queue, job.id))
    assert queue.get(job.id).status == "failed"


@pytest.fixture
def demo_registry(settings):
    return default_registry(Settings(data_root=settings.data_root, enable_demo_jobs=True))


async def test_demo_job_runs_every_step_and_reports_progress(queue, layout, demo_registry):
    job = demo_registry.enqueue(queue, "demo.steps", {"steps": 3, "step_seconds": 0})
    await run_until(make_runner(queue, demo_registry, layout), finished(queue, job.id))
    done = queue.get(job.id)
    assert (done.status, done.progress) == ("succeeded", 1.0)
    assert [step.name for step in queue.steps(job.id)] == ["step-1", "step-2", "step-3"]
    runs = (layout.root / "projects" / "_jobs" / job.id / "runs.log").read_text().split()
    assert runs == ["step-1", "step-2", "step-3"]


async def test_demo_failure_and_invalid_input_fail_the_job(queue, layout, demo_registry):
    failing = demo_registry.enqueue(queue, "demo.steps", {"steps": 2, "step_seconds": 0, "fail_at_step": 2})
    invalid = demo_registry.enqueue(queue, "demo.steps", {"steps": 99})
    await run_until(make_runner(queue, demo_registry, layout),
                    lambda: finished(queue, failing.id)() and finished(queue, invalid.id)())
    assert queue.get(failing.id).status == "failed"
    assert "step 2" in queue.get(failing.id).error_redacted
    assert queue.get(invalid.id).status == "failed"
    assert "invalid demo input" in queue.get(invalid.id).error_redacted
