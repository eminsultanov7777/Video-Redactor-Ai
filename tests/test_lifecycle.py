from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.config.settings import RuntimeSettings
from src.main import create_app
from src.runtime.host import QualificationReport
from src.runtime.instance import SingleInstance
from src.runtime.lifecycle import ApplicationRuntime, RuntimeStartupError


class FakeContainment:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class FakePower:
    def __init__(self):
        self.closed = False

    async def close(self):
        self.closed = True


def test_runtime_shutdown_releases_lock_and_runtime_resources(tmp_path, settings_factory):
    containment = FakeContainment()
    power = FakePower()
    report = QualificationReport("now", "test", str(tmp_path / "data"), True, (), {})
    runtime = ApplicationRuntime(
        tmp_path,
        tmp_path / "skills",
        settings_loader=lambda: settings_factory(DATA_ROOT=str(tmp_path / "data")),
        host_qualifier=lambda *_args: report,
        containment_factory=lambda: containment,
        power_factory=lambda: power,
    )
    runtime.start()
    pid_file = tmp_path / "data" / "run" / "backend.pid"
    assert pid_file.exists()
    asyncio.run(runtime.stop())
    assert containment.closed
    assert power.closed
    assert not pid_file.exists()
    # A clean shutdown allows a new instance to acquire the same root.
    other = ApplicationRuntime(
        tmp_path,
        tmp_path / "skills",
        settings_loader=lambda: settings_factory(DATA_ROOT=str(tmp_path / "data")),
        host_qualifier=lambda *_args: report,
        containment_factory=FakeContainment,
        power_factory=FakePower,
    )
    other.start()
    asyncio.run(other.stop())


def test_fastapi_lifespan_stops_runtime_on_exit():
    class FakeRuntime:
        started = False
        stopped = False

        def start(self):
            self.started = True

        async def stop(self):
            self.stopped = True

    runtime = FakeRuntime()
    app = create_app(lambda: runtime)  # type: ignore[arg-type]
    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok", "mode": "scaffold-only"}
        assert runtime.started
    assert runtime.stopped


def test_startup_failure_releases_lock_and_process_containment(tmp_path, settings_factory):
    containment = FakeContainment()
    report = QualificationReport("now", "test", str(tmp_path / "data"), True, (), {})
    runtime = ApplicationRuntime(
        tmp_path,
        tmp_path / "skills",
        settings_loader=lambda: settings_factory(DATA_ROOT=str(tmp_path / "data")),
        host_qualifier=lambda *_args: report,
        containment_factory=lambda: containment,  # type: ignore[arg-type]
        power_factory=lambda: (_ for _ in ()).throw(RuntimeError("power init failed")),  # type: ignore[arg-type]
    )
    with pytest.raises(RuntimeError, match="power init failed"):
        runtime.start()
    assert containment.closed
    assert not (tmp_path / "data" / "run" / "backend.pid").exists()
    # Failed startup does not leave the lock held.
    instance = SingleInstance(tmp_path / "data" / "run")
    instance.acquire()
    instance.release()


def test_invalid_global_settings_reject_runtime_startup(tmp_path):
    runtime = ApplicationRuntime(
        tmp_path,
        tmp_path / "skills",
        settings_loader=lambda: RuntimeSettings(_env_file=None),
    )
    with pytest.raises(RuntimeStartupError, match="invalid runtime configuration"):
        runtime.start()
    assert runtime.instance is None
