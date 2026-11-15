from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
from pathlib import Path

import pytest

from src.runtime.process import ProcessSupervisor, SubprocessFailure, SubprocessTimeout, child_environment


def test_subprocess_nonzero_exit_is_reported_and_logged(tmp_path):
    async def exercise():
        supervisor = ProcessSupervisor()
        with pytest.raises(SubprocessFailure) as exc:
            await supervisor.run(
                Path(sys.executable),
                ["-c", "import sys; print('failed output'); sys.exit(7)"],
                cwd=tmp_path,
                workspace_root=tmp_path,
                log_path=tmp_path / "logs" / "failed.log",
                timeout_seconds=10,
            )
        assert exc.value.returncode == 7
        assert "failed output" in exc.value.log_path.read_text(encoding="utf-8", errors="replace")
        await supervisor.close()

    asyncio.run(exercise())


def test_subprocess_timeout_terminates_child(tmp_path):
    async def exercise():
        supervisor = ProcessSupervisor()
        with pytest.raises(SubprocessTimeout):
            await supervisor.run(
                Path(sys.executable),
                ["-c", "import time; time.sleep(30)"],
                cwd=tmp_path,
                workspace_root=tmp_path,
                log_path=tmp_path / "timeout.log",
                timeout_seconds=0.1,
            )
        assert not supervisor._children
        await supervisor.close()

    asyncio.run(exercise())


def test_child_environment_excludes_service_secrets():
    child = child_environment({
        "PATH": "C:\\Windows",
        "TELEGRAM_BOT_TOKEN": "bot-secret",
        "YOUTUBE_CLIENT_SECRET": "youtube-secret",
        "OPENAI_API_KEY": "api-secret",
        "SYSTEMROOT": "C:\\Windows",
    })
    assert child["PATH"] == "C:\\Windows"
    assert child["SYSTEMROOT"] == "C:\\Windows"
    assert not {"TELEGRAM_BOT_TOKEN", "YOUTUBE_CLIENT_SECRET", "OPENAI_API_KEY"} & child.keys()


def test_large_child_output_is_file_backed_and_does_not_deadlock(tmp_path):
    async def exercise():
        supervisor = ProcessSupervisor()
        log = tmp_path / "large.log"
        await supervisor.run(
            Path(sys.executable),
            ["-c", "import sys; sys.stdout.write('x' * 8_000_000)"],
            cwd=tmp_path,
            workspace_root=tmp_path,
            log_path=log,
            timeout_seconds=20,
        )
        assert log.stat().st_size == 8_000_000
        await supervisor.close()

    asyncio.run(exercise())


def test_timeout_termination_does_not_block_the_event_loop(tmp_path, monkeypatch):
    from src.runtime import process as process_module

    original = process_module._RunningChild.terminate_tree
    finished = threading.Event()

    def slow_terminate(child, timeout_seconds=10.0):
        try:
            time.sleep(0.25)
            return original(child, timeout_seconds)
        finally:
            finished.set()

    monkeypatch.setattr(process_module._RunningChild, "terminate_tree", slow_terminate)

    async def exercise():
        supervisor = ProcessSupervisor()
        ticks = 0

        async def ticker():
            nonlocal ticks
            while not finished.is_set():
                ticks += 1
                await asyncio.sleep(0.01)

        tick_task = asyncio.create_task(ticker())
        with pytest.raises(SubprocessTimeout):
            await supervisor.run(
                Path(sys.executable), ["-c", "import time; time.sleep(30)"],
                cwd=tmp_path, workspace_root=tmp_path, log_path=tmp_path / "timeout-responsive.log",
                timeout_seconds=0.05,
            )
        await tick_task
        assert ticks >= 3
        assert not supervisor._children
        await supervisor.close()

    asyncio.run(exercise())


def test_cancellation_termination_does_not_block_event_loop_or_leave_managed_child(tmp_path, monkeypatch):
    from src.runtime import process as process_module

    original = process_module._RunningChild.terminate_tree
    finished = threading.Event()

    def slow_terminate(child, timeout_seconds=10.0):
        try:
            time.sleep(0.25)
            return original(child, timeout_seconds)
        finally:
            finished.set()

    monkeypatch.setattr(process_module._RunningChild, "terminate_tree", slow_terminate)

    async def exercise():
        supervisor = ProcessSupervisor()
        run_task = asyncio.create_task(supervisor.run(
            Path(sys.executable), ["-c", "import time; time.sleep(30)"],
            cwd=tmp_path, workspace_root=tmp_path, log_path=tmp_path / "cancel.log", timeout_seconds=30,
        ))
        deadline = time.monotonic() + 5
        while not supervisor._children and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        assert supervisor._children
        ticks = 0

        async def ticker():
            nonlocal ticks
            while not finished.is_set():
                ticks += 1
                await asyncio.sleep(0.01)

        tick_task = asyncio.create_task(ticker())
        run_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run_task
        await tick_task
        assert ticks >= 3
        assert not supervisor._children
        await supervisor.close()

    asyncio.run(exercise())


def test_subprocess_rejects_shims_and_workspaces_outside_scope(tmp_path):
    supervisor = ProcessSupervisor()

    async def exercise():
        for suffix in (".cmd", ".bat"):
            with pytest.raises(ValueError, match="command shims"):
                await supervisor.run(
                    tmp_path / f"evil{suffix}", [], cwd=tmp_path, workspace_root=tmp_path,
                    log_path=tmp_path / "x.log", timeout_seconds=2,
                )
        outside = tmp_path.parent
        with pytest.raises(ValueError, match="workspace"):
            await supervisor.run(
                Path(sys.executable),
                ["-c", "pass"],
                cwd=outside,
                workspace_root=tmp_path,
                log_path=tmp_path / "x.log",
                timeout_seconds=2,
            )
        await supervisor.close()

    asyncio.run(exercise())


def test_explicit_shell_flag_is_false_on_posix(tmp_path, monkeypatch):
    if os.name == "nt":
        pytest.skip("Windows execution uses CreateProcessW directly")
    from src.runtime import process as process_module

    real_popen = process_module.subprocess.Popen
    calls: list[bool] = []

    def checked_popen(*args, **kwargs):
        calls.append(kwargs["shell"])
        return real_popen(*args, **kwargs)

    monkeypatch.setattr(process_module.subprocess, "Popen", checked_popen)

    async def exercise():
        supervisor = ProcessSupervisor()
        await supervisor.run(
            Path(sys.executable), ["-c", "pass"], cwd=tmp_path, workspace_root=tmp_path,
            log_path=tmp_path / "no-shell.log", timeout_seconds=5,
        )
        await supervisor.close()

    asyncio.run(exercise())
    assert calls == [False]


def test_supported_windows_selector_event_loop(tmp_path):
    if os.name != "nt":
        pytest.skip("Windows event-loop policy test")
    selector_policy = getattr(asyncio, "WindowsSelectorEventLoopPolicy", None)
    if selector_policy is None:
        pytest.skip("Windows Selector policy is unavailable in this Python runtime")
    previous = asyncio.get_event_loop_policy()
    asyncio.set_event_loop_policy(selector_policy())
    try:
        async def exercise():
            supervisor = ProcessSupervisor()
            result = await supervisor.run(
                Path(sys.executable), ["-c", "pass"], cwd=tmp_path, workspace_root=tmp_path,
                log_path=tmp_path / "selector.log", timeout_seconds=5,
            )
            assert result.returncode == 0
            await supervisor.close()

        asyncio.run(exercise())
    finally:
        asyncio.set_event_loop_policy(previous)


def test_per_task_job_closes_even_when_direct_child_already_exited():
    from src.runtime.process import _RunningChild

    class ExitedProcess:
        pid = 123456

        def poll(self):
            return 0

    class TrackingJob:
        closed = False

        def close(self):
            self.closed = True

    job = TrackingJob()
    child = _RunningChild(ExitedProcess(), job)  # type: ignore[arg-type]
    child.close()
    assert job.closed


def test_supervisor_shutdown_racing_with_child_exit_awaits_cleanup(tmp_path):
    async def exercise():
        supervisor = ProcessSupervisor()
        run_task = asyncio.create_task(supervisor.run(
            Path(sys.executable), ["-c", "import time; time.sleep(0.1)"],
            cwd=tmp_path, workspace_root=tmp_path, log_path=tmp_path / "shutdown-race.log",
            timeout_seconds=5,
        ))
        await asyncio.sleep(0.08)
        await supervisor.close()
        try:
            await run_task
        except SubprocessFailure:
            # Shutdown may win the race and terminate the exact managed child.
            pass
        assert not supervisor._children
        assert not supervisor._run_tasks

    asyncio.run(exercise())
