from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from src.runtime.process import ProcessSupervisor, SubprocessFailure, SubprocessTimeout


class NoopContainment:
    def assign(self, _process):
        return None

    def close(self):
        return None


def test_subprocess_nonzero_exit_is_reported_and_logged(tmp_path):
    async def exercise():
        supervisor = ProcessSupervisor(NoopContainment())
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
        supervisor = ProcessSupervisor(NoopContainment())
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


def test_subprocess_rejects_shims_and_workspaces_outside_scope(tmp_path):
    supervisor = ProcessSupervisor(NoopContainment())

    async def exercise():
        with pytest.raises(ValueError, match="command shims"):
            await supervisor.run(
                tmp_path / "evil.cmd",
                [],
                cwd=tmp_path,
                workspace_root=tmp_path,
                log_path=tmp_path / "x.log",
                timeout_seconds=2,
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
