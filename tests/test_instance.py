from __future__ import annotations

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
