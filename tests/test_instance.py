from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from src.runtime.instance import AlreadyRunningError, SingleInstance


def test_single_instance_lock_and_pid_cleanup(tmp_path):
    first = SingleInstance(tmp_path / "run")
    second = SingleInstance(tmp_path / "run")
    first.acquire()
    try:
        assert first.pid_path.read_text(encoding="utf-8").strip()
        with pytest.raises(AlreadyRunningError):
            second.acquire()
    finally:
        first.release()
    assert not first.pid_path.exists()
    second.acquire()
    second.release()


def test_single_instance_cross_process_and_stale_lock_after_hard_termination(tmp_path):
    run_dir = tmp_path / "run"
    ready = tmp_path / "ready.flag"
    project_root = Path(__file__).resolve().parents[1]
    code = (
        "import sys,time; from pathlib import Path; "
        "from src.runtime.instance import SingleInstance; "
        "lock=SingleInstance(Path(sys.argv[1])); lock.acquire(); "
        "Path(sys.argv[2]).write_text('ready',encoding='utf-8'); time.sleep(60)"
    )
    holder = subprocess.Popen(
        [sys.executable, "-c", code, str(run_dir), str(ready)],
        cwd=project_root,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        shell=False,
        env={**os.environ, "PYTHONUTF8": "1"},
    )
    try:
        deadline = time.monotonic() + 5
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert ready.exists()
        competing = SingleInstance(run_dir)
        started = time.monotonic()
        with pytest.raises(AlreadyRunningError):
            competing.acquire()
        assert time.monotonic() - started < 2
        holder.terminate()  # exact Popen process handle; no process-name search
        holder.wait(timeout=5)
        deadline = time.monotonic() + 2
        while True:
            recovered = SingleInstance(run_dir)
            try:
                recovered.acquire()
                recovered.release()
                break
            except AlreadyRunningError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)
    finally:
        if holder.poll() is None:
            holder.terminate()
            holder.wait(timeout=5)
