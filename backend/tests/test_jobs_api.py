from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

BASE = "http://127.0.0.1:8765"


def _client(settings, tmp_path):
    client = TestClient(create_app(settings, frontend_dist=tmp_path / "no-dist"), base_url=BASE)
    return client


def _authorize(client: TestClient) -> TestClient:
    token = client.get("/api/v1/session", headers={"Sec-Fetch-Site": "same-origin"}).json()["token"]
    client.headers["X-Studio-Token"] = token
    return client


@pytest.fixture
def client(settings, tmp_path):
    with _client(settings, tmp_path) as value:
        yield _authorize(value)


@pytest.fixture
def demo_client(settings, tmp_path):
    with _client(Settings(data_root=settings.data_root, enable_demo_jobs=True), tmp_path) as value:
        yield _authorize(value)


def test_job_types_list_only_user_startable_types(client):
    assert [t["name"] for t in client.get("/api/v1/job-types").json()] == ["system.backup"]


def test_demo_job_types_appear_only_when_enabled(demo_client):
    assert [t["name"] for t in demo_client.get("/api/v1/job-types").json()] == [
        "demo.no_retry", "demo.steps", "demo.verify", "system.backup"]


def test_start_list_get_and_log_a_job(client):
    created = client.post("/api/v1/jobs", json={"type": "system.backup"})
    assert created.status_code == 201
    job = created.json()
    assert job["status"] == "queued" and job["retry_policy"] == "resume" and job["payload"] == {}
    listed = client.get("/api/v1/jobs").json()["jobs"]
    assert [item["id"] for item in listed] == [job["id"]]
    detail = client.get(f"/api/v1/jobs/{job['id']}").json()
    assert detail["steps"] == [] and detail["id"] == job["id"]
    page = client.get(f"/api/v1/jobs/{job['id']}/logs").json()
    assert page["logs"][0]["message"] == "queued system.backup"
    assert client.get(f"/api/v1/jobs/{job['id']}/logs", params={"after": page["next_after"]}).json() == {
        "logs": [], "next_after": page["next_after"]}


@pytest.mark.parametrize("body", [{"type": "demo.steps"}, {"type": "unknown.type"}, {"type": ""}, {}])
def test_unknown_or_disabled_job_types_are_rejected(client, body):
    assert client.post("/api/v1/jobs", json=body).status_code == 422


SECRET = "sk-or-v1-" + "a1b2c3d4" * 4


@pytest.mark.parametrize("payload", [
    {"api_key": "x"},                       # unexpected field (and a secret-named key)
    {"steps": 2, "note": SECRET},           # unexpected field carrying a credential
    {"steps": SECRET},                      # credential under an ordinary, allowed key
])
def test_unexpected_fields_and_credentials_are_rejected_without_echoing_them(demo_client, payload):
    response = demo_client.post("/api/v1/jobs", json={"type": "demo.steps", "payload": payload})
    assert response.status_code == 422
    assert SECRET not in response.text and "a1b2c3d4" not in response.text
    assert demo_client.get("/api/v1/jobs").json()["jobs"] == []


def test_credentials_nested_in_lists_or_dicts_never_reach_the_queue(client):
    from app.jobs.queue import UnsafePayloadError

    queue = client.app.state.queue
    for payload in ({"items": [{"value": SECRET}]}, {"outer": {"inner": [1, "Bearer abcdefghijklmnop"]}},
                    {"url": "https://user:hunter2pass@example.com/x"}):
        with pytest.raises(UnsafePayloadError) as error:
            queue.enqueue("t.any", retry_policy="fail", payload=payload)
        assert SECRET not in str(error.value) and "hunter2" not in str(error.value)
    assert queue.list_jobs() == []


def test_results_errors_and_logs_are_redacted_before_display(client):
    """Defense in depth: even a row written by older code is redacted on the way out."""
    import json as _json

    from sqlalchemy import update

    from app.db.models import Job

    queue = client.app.state.queue
    job = queue.enqueue("t.any", retry_policy="fail")
    queue.log(job.id, "error", f"connection failed with {SECRET}")
    with queue.database.write() as session:
        session.execute(update(Job).where(Job.id == job.id).values(
            status="failed", error_redacted=f"boom {SECRET}",
            result_json=_json.dumps({"nested": {"list": [SECRET, "ok"]}})))
    detail = client.get(f"/api/v1/jobs/{job.id}").text
    logs = client.get(f"/api/v1/jobs/{job.id}/logs").text
    listing = client.get("/api/v1/jobs").text
    for body in (detail, logs, listing):
        assert SECRET not in body and "a1b2c3d4" not in body
    assert '"ok"' in detail


def test_write_requests_must_be_json(client):
    response = client.post("/api/v1/jobs", content="type=system.backup",
                           headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert response.status_code == 415
    assert client.post("/api/v1/jobs", content=b"{}", headers={"Content-Type": "text/plain"}).status_code == 415


def test_cancel_and_retry(client):
    job = client.post("/api/v1/jobs", json={"type": "system.backup"}).json()
    cancelled = client.post(f"/api/v1/jobs/{job['id']}/cancel", json={})
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    retried = client.post(f"/api/v1/jobs/{job['id']}/retry", json={})
    assert retried.status_code == 201 and retried.json()["retry_of"] == job["id"]
    assert client.post(f"/api/v1/jobs/{retried.json()['id']}/retry", json={}).status_code == 409


def test_unknown_job_is_404(client):
    assert client.get("/api/v1/jobs/job_missing").status_code == 404
    assert client.get("/api/v1/jobs/job_missing/logs").status_code == 404
    assert client.post("/api/v1/jobs/job_missing/cancel", json={}).status_code == 404


def test_list_filters_and_paging(demo_client):
    first = demo_client.post("/api/v1/jobs", json={"type": "demo.steps"}).json()
    second = demo_client.post("/api/v1/jobs", json={"type": "system.backup"}).json()
    demo_client.post(f"/api/v1/jobs/{first['id']}/cancel", json={})
    assert [j["id"] for j in demo_client.get("/api/v1/jobs", params={"status": "cancelled"}).json()["jobs"]] == [
        first["id"]]
    assert [j["id"] for j in demo_client.get("/api/v1/jobs", params={"type": "system.backup"}).json()["jobs"]] == [
        second["id"]]
    one = demo_client.get("/api/v1/jobs", params={"limit": 1}).json()
    assert [j["id"] for j in one["jobs"]] == [second["id"]] and one["next_cursor"]
    rest = demo_client.get("/api/v1/jobs", params={"limit": 1, "cursor": one["next_cursor"]}).json()
    assert [j["id"] for j in rest["jobs"]] == [first["id"]] and rest["next_cursor"] is None
    assert demo_client.get("/api/v1/jobs", params={"limit": 0}).status_code == 422
    assert demo_client.get("/api/v1/jobs", params={"status": "bogus"}).status_code == 422
    for bad in ("garbage", "2026-11-20T00:00:00.000000Z~", "not-a-time~job_x"):
        assert demo_client.get("/api/v1/jobs", params={"cursor": bad}).status_code == 422


def test_paging_never_skips_or_repeats_jobs_that_share_a_timestamp(client):
    from datetime import datetime, timezone

    from sqlalchemy import update

    from app.db.models import Job

    queue = client.app.state.queue
    tied = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
    ids = [queue.enqueue("t.any", retry_policy="fail").id for _ in range(7)]
    with queue.database.write() as session:
        session.execute(update(Job).values(created_at=tied))
    seen: list[str] = []
    cursor = None
    for _ in range(10):
        params = {"limit": 3} | ({"cursor": cursor} if cursor else {})
        page = client.get("/api/v1/jobs", params=params).json()
        seen += [job["id"] for job in page["jobs"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == len(set(seen)) == 7, seen
    assert seen == sorted(ids, reverse=True)


def test_dashboard_counts_recent_jobs_and_worker(client):
    client.post("/api/v1/jobs", json={"type": "system.backup"})
    body = client.get("/api/v1/dashboard").json()
    assert body["counts"] == {"running": 0, "queued": 1, "needs_verification": 0, "failed_recent": 0}
    assert len(body["recent_jobs"]) == 1 and body["worker"]["online"] is False


def test_jobs_endpoints_require_the_token(settings, tmp_path):
    with _client(settings, tmp_path) as anonymous:
        assert anonymous.get("/api/v1/jobs").status_code == 401
        assert anonymous.post("/api/v1/jobs", json={"type": "system.backup"}).status_code == 401
        assert anonymous.get("/api/v1/dashboard").status_code == 401


def test_backup_started_through_the_api_completes_with_the_worker(client, settings):
    """End to end: API enqueues, an in-process runner executes, API reports the result."""
    import asyncio

    from app.jobs.runtime import JobRunner

    job = client.post("/api/v1/jobs", json={"type": "system.backup"}).json()
    state = client.app.state
    runner = JobRunner(state.queue, state.registry, state.layout, worker_id="t", poll_seconds=0.05,
                       heartbeat_seconds=0.5, recover_seconds=5)

    async def run() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(runner.run(stop))
        for _ in range(400):
            if (await asyncio.to_thread(state.queue.get, job["id"])).status == "succeeded":
                break
            await asyncio.sleep(0.05)
        stop.set()
        await task

    asyncio.run(run())
    detail = client.get(f"/api/v1/jobs/{job['id']}").json()
    assert detail["status"] == "succeeded" and detail["result"]["path"].startswith("backups/")
    assert [step["name"] for step in detail["steps"]] == ["backup"]
