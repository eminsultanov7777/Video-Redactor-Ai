from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.config.settings import RuntimeSettings
from src.main import create_app
from src.runtime.host import HostQualificationError, QualificationReport
from src.runtime.instance import SingleInstance
from src.runtime.lifecycle import ApplicationRuntime, RuntimeStartupError
from src.runtime.instance import AlreadyRunningError


class FakePower:
    def __init__(self):
        self.closed = False

    async def close(self):
        self.closed = True


def test_runtime_shutdown_releases_lock_and_runtime_resources(tmp_path, settings_factory):
    repository = tmp_path / "repo"
    repository.mkdir()
    power = FakePower()
    report = QualificationReport("now", "test", str(tmp_path / "data"), True, (), {})
    runtime = ApplicationRuntime(
        repository,
        tmp_path / "skills",
        settings_loader=lambda: settings_factory(DATA_ROOT=str(tmp_path / "data")),
        host_qualifier=lambda *_args, **_kwargs: report,
        power_factory=lambda: power,
    )
    runtime.start()
    pid_file = tmp_path / "data" / "run" / "backend.pid"
    assert pid_file.exists()
    asyncio.run(runtime.stop())
    assert runtime.processes is not None
    assert power.closed
    assert not pid_file.exists()
    # A clean shutdown allows a new instance to acquire the same root.
    other = ApplicationRuntime(
        repository,
        tmp_path / "skills",
        settings_loader=lambda: settings_factory(DATA_ROOT=str(tmp_path / "data")),
        host_qualifier=lambda *_args, **_kwargs: report,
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


def test_startup_failure_releases_lock(tmp_path, settings_factory):
    repository = tmp_path / "repo"
    repository.mkdir()
    report = QualificationReport("now", "test", str(tmp_path / "data"), True, (), {})
    runtime = ApplicationRuntime(
        repository,
        tmp_path / "skills",
        settings_loader=lambda: settings_factory(DATA_ROOT=str(tmp_path / "data")),
        host_qualifier=lambda *_args, **_kwargs: report,
        power_factory=lambda: (_ for _ in ()).throw(RuntimeError("power init failed")),  # type: ignore[arg-type]
    )
    with pytest.raises(RuntimeError, match="power init failed"):
        runtime.start()
    assert not (tmp_path / "data" / "run" / "backend.pid").exists()
    # Failed startup does not leave the lock held.
    instance = SingleInstance(tmp_path / "data" / "run")
    instance.acquire()
    instance.release()


def test_host_qualification_failure_releases_lock(tmp_path, settings_factory):
    repository = tmp_path / "repo"
    repository.mkdir()
    data_root = tmp_path / "data"
    failed_report = QualificationReport(
        "now", "test", str(data_root), False, (), {},
    )
    runtime = ApplicationRuntime(
        repository, repository / "skills",
        settings_loader=lambda: settings_factory(DATA_ROOT=str(data_root)),
        host_qualifier=lambda *_args, **_kwargs: failed_report,
    )
    with pytest.raises(HostQualificationError):
        runtime.start()
    instance = SingleInstance(data_root / "run")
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


def test_competing_runtime_exits_before_host_probes(tmp_path, settings_factory):
    repository = tmp_path / "repo"
    repository.mkdir()
    data_root = tmp_path / "data"
    run_dir = data_root / "run"
    ready = tmp_path / "holder-ready"
    marker = tmp_path / "host-probe-called"
    code = (
        "import sys,time; from pathlib import Path; "
        "from src.runtime.instance import SingleInstance; "
        "lock=SingleInstance(Path(sys.argv[1])); lock.acquire(); "
        "Path(sys.argv[2]).write_text('ready',encoding='utf-8'); time.sleep(60)"
    )
    holder = subprocess.Popen(
        [sys.executable, "-c", code, str(run_dir), str(ready)], cwd=Path(__file__).resolve().parents[1],
        shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env={**os.environ, "PYTHONUTF8": "1"},
    )
    try:
        deadline = time.monotonic() + 5
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert ready.exists()
        run_dir = data_root / "run"
        before = {
            child.name: (child.stat().st_size, child.stat().st_mtime_ns)
            for child in run_dir.iterdir()
        }

        def probed_host(*_args, **_kwargs):
            marker.write_text("called", encoding="utf-8")
            return _report_for_test()

        runtime = ApplicationRuntime(
            repository, repository / "skills",
            settings_loader=lambda: settings_factory(DATA_ROOT=str(data_root)),
            host_qualifier=probed_host,
        )
        started = time.monotonic()
        with pytest.raises(AlreadyRunningError):
            runtime.start()
        assert time.monotonic() - started < 2
        assert not marker.exists()
        after = {
            child.name: (child.stat().st_size, child.stat().st_mtime_ns)
            for child in run_dir.iterdir()
        }
        assert after == before
    finally:
        holder.terminate()
        holder.wait(timeout=5)


def _report_for_test():
    return QualificationReport("now", "test", "C:\\test", True, (), {})
