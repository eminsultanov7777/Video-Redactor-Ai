from __future__ import annotations

import json

import pytest

from app.config import Settings
from app.db.backup import verify_backup
from app.db.engine import Database
from app.db.schema import ensure_database
from app.jobs import handlers
from app.jobs.catalog import default_registry
from app.jobs.queue import JobQueue
from app.jobs.runtime import InvalidJobInputError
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


@pytest.fixture
def registry(settings):
    return default_registry(settings)


def test_demo_types_are_registered_only_when_enabled(settings):
    assert [t.name for t in default_registry(settings).user_startable()] == ["system.backup"]
    enabled = Settings(data_root=settings.data_root, enable_demo_jobs=True)
    assert [t.name for t in default_registry(enabled).user_startable()] == [
        "demo.no_retry", "demo.steps", "demo.verify", "system.backup"]


async def test_backup_job_records_the_artifact_and_returns_its_identity(queue, layout, registry):
    job = registry.enqueue(queue, "system.backup")
    await run_until(make_runner(queue, registry, layout), finished(queue, job.id))
    done = queue.get(job.id)
    assert done.status == "succeeded", done.error_redacted
    result = json.loads(done.result_json)
    step = queue.step(job.id, "backup")
    # The checkpoint is bound to the actual artifact: path, SHA-256 and size match the result.
    assert (step.output_path, step.sha256, step.size_bytes) == (result["path"], result["sha256"], result["size_bytes"])
    assert result["path"].startswith("backups/") and result["reused"] is False
    assert verify_backup(layout.root / result["path"]).sha256 == result["sha256"]


def _reset_to_queued(queue: JobQueue, job_id: str) -> None:
    from sqlalchemy import update

    from app.db.models import Job

    with queue.database.write() as session:
        session.execute(update(Job).where(Job.id == job_id).values(status="queued", finished_at=None))


async def test_resumed_backup_reuses_a_verified_artifact(queue, layout, registry):
    job = registry.enqueue(queue, "system.backup")
    await run_until(make_runner(queue, registry, layout), finished(queue, job.id))
    first = json.loads(queue.get(job.id).result_json)
    _reset_to_queued(queue, job.id)  # as if the worker died after the step but before finishing the job
    await run_until(make_runner(queue, registry, layout, worker_id="w2"), finished(queue, job.id))
    second = json.loads(queue.get(job.id).result_json)
    assert second == {**first, "reused": True}
    assert len(list(layout.folder("backups").glob("*.sqlite"))) == 1


@pytest.mark.parametrize("damage", ["missing", "corrupted", "manifest_removed"])
async def test_a_missing_or_corrupted_backup_artifact_is_never_accepted(queue, layout, registry, damage):
    job = registry.enqueue(queue, "system.backup")
    await run_until(make_runner(queue, registry, layout), finished(queue, job.id))
    first = json.loads(queue.get(job.id).result_json)
    artifact = layout.root / first["path"]
    if damage == "missing":
        artifact.unlink()
    elif damage == "corrupted":
        data = bytearray(artifact.read_bytes())
        data[len(data) // 2] ^= 0xFF
        artifact.write_bytes(bytes(data))
    else:
        artifact.with_suffix(".json").unlink()  # hash still matches, but the backup no longer verifies
    _reset_to_queued(queue, job.id)
    await run_until(make_runner(queue, registry, layout, worker_id="w2"), finished(queue, job.id))
    done = queue.get(job.id)
    second = json.loads(done.result_json)
    assert done.status == "succeeded" and second["reused"] is False
    assert second["path"] != first["path"], "a damaged artifact must be replaced by a new verified backup"
    assert verify_backup(layout.root / second["path"]).sha256 == second["sha256"]
    assert any("running it again" in line.message_redacted for line in queue.logs(job.id))


@pytest.mark.parametrize("payload", [{"target": "elsewhere"}, {"steps": 3}])
def test_backup_rejects_any_input_at_enqueue(queue, registry, payload):
    with pytest.raises(InvalidJobInputError) as error:
        registry.enqueue(queue, "system.backup", payload)
    assert "elsewhere" not in str(error.value)
    assert queue.list_jobs() == []


@pytest.fixture
def demo_registry(settings):
    return default_registry(Settings(data_root=settings.data_root, enable_demo_jobs=True))


async def test_demo_job_runs_every_step_and_reports_progress(queue, layout, demo_registry):
    job = demo_registry.enqueue(queue, "demo.steps", {"steps": 3, "step_seconds": 0})
    assert json.loads(job.payload_json) == {"steps": 3, "step_seconds": 0.0, "child_seconds": 0.0,
                                            "fail_at_step": None}
    await run_until(make_runner(queue, demo_registry, layout), finished(queue, job.id))
    done = queue.get(job.id)
    assert (done.status, done.progress, done.result_json) == ("succeeded", 1.0, '{"steps": 3}')
    assert [step.name for step in queue.steps(job.id)] == ["step-1", "step-2", "step-3"]
    runs = (layout.root / "projects" / "_jobs" / job.id / "runs.log").read_text().split()
    assert runs == ["step-1", "step-2", "step-3"]


async def test_demo_failure_fails_the_job(queue, layout, demo_registry):
    failing = demo_registry.enqueue(queue, "demo.steps", {"steps": 2, "step_seconds": 0, "fail_at_step": 2})
    await run_until(make_runner(queue, demo_registry, layout), finished(queue, failing.id))
    assert queue.get(failing.id).status == "failed"
    assert "step 2" in queue.get(failing.id).error_redacted


@pytest.mark.parametrize("payload", [{"steps": 99}, {"steps": 2, "extra": True}, {"steps": "many"}])
def test_invalid_demo_input_is_rejected_at_enqueue(queue, demo_registry, payload):
    with pytest.raises(InvalidJobInputError):
        demo_registry.enqueue(queue, "demo.steps", payload)


async def test_a_handler_returning_the_wrong_result_type_fails_the_job(queue, layout, registry):
    from dataclasses import replace

    from app.jobs.runtime import HandlerRegistry

    async def wrong(ctx):
        return {"path": "backups/x.sqlite"}

    bad = HandlerRegistry([replace(registry.get("system.backup"), handler=wrong)])
    job = bad.enqueue(queue, "system.backup")
    await run_until(make_runner(queue, bad, layout), finished(queue, job.id))
    done = queue.get(job.id)
    assert done.status == "failed" and "expected BackupResult" in done.error_redacted
    assert done.result_json is None


def test_handlers_module_exposes_only_strict_models():
    for model in (handlers.BackupResult, handlers.DemoInput, handlers.DemoResult):
        assert model.model_config.get("extra") == "forbid"
