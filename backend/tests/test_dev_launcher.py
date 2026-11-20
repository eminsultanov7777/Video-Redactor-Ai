"""The development launcher must never leave orphaned child processes."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.test_job_object_membership import _alive, _wait_dead

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows Job Objects")

BACKEND_ROOT = Path(__file__).resolve().parents[1]
SLEEPER = "import os,sys,time; open(sys.argv[1],'w').write(str(os.getpid())); time.sleep(120)"
GRANDPARENT = (
    "import subprocess,sys,time; "
    "subprocess.Popen([sys.executable,'-c',sys.argv[2],sys.argv[1]]); time.sleep(120)"
)


def _launcher_code(tmp_path: Path, stop_after: float | None) -> str:
    return (
        "import sys; from pathlib import Path; from app.dev import Command, run_children; "
        f"tmp = Path({str(tmp_path)!r}); exe = Path(sys.executable); "
        "run_children(["
        f"Command('direct', exe, ('-c', {SLEEPER!r}, str(tmp / 'a.pid')), tmp), "
        f"Command('grandchild', exe, ('-c', {GRANDPARENT!r}, str(tmp / 'b.pid'), {SLEEPER!r}), tmp)"
        f"], pid_file=tmp / 'launcher.pid', stop_after={stop_after!r})"
    )


def _wait_files(*paths: Path, timeout: float = 60) -> list[int]:
    deadline = time.monotonic() + timeout
    while not all(path.is_file() and path.read_text() for path in paths):
        assert time.monotonic() < deadline, f"not started: {[p.name for p in paths if not p.is_file()]}"
        time.sleep(0.05)
    return [int(path.read_text()) for path in paths]


def test_hard_killing_the_launcher_kills_children_and_grandchildren(tmp_path):
    launcher = subprocess.Popen([sys.executable, "-c", _launcher_code(tmp_path, None)], cwd=BACKEND_ROOT,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        launcher_pid, direct, grandchild = _wait_files(tmp_path / "launcher.pid", tmp_path / "a.pid",
                                                       tmp_path / "b.pid")
        assert _alive(direct) and _alive(grandchild)
        # Kill only the interpreter that holds the job handle - not its tree.
        subprocess.run(["taskkill", "/PID", str(launcher_pid), "/F"], capture_output=True, check=True)
        assert _wait_dead(direct), "direct child survived the launcher"
        assert _wait_dead(grandchild), "grandchild survived the launcher"
    finally:
        subprocess.run(["taskkill", "/PID", str(launcher.pid), "/T", "/F"], capture_output=True, check=False)
        launcher.wait(timeout=30)


def test_a_normal_stop_terminates_every_child(tmp_path):
    launcher = subprocess.Popen([sys.executable, "-c", _launcher_code(tmp_path, 3.0)], cwd=BACKEND_ROOT,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    output, _ = launcher.communicate(timeout=120)
    direct, grandchild = _wait_files(tmp_path / "a.pid", tmp_path / "b.pid", timeout=1)
    assert launcher.returncode == 0, output.decode(errors="replace")
    assert b"dev processes stopped" in output
    assert _wait_dead(direct) and _wait_dead(grandchild)


def test_one_exiting_child_does_not_stop_the_others(tmp_path):
    code = (
        "import sys; from pathlib import Path; from app.dev import Command, run_children; "
        f"tmp = Path({str(tmp_path)!r}); exe = Path(sys.executable); "
        "run_children([Command('quick', exe, ('-c', 'pass'), tmp), "
        f"Command('slow', exe, ('-c', {SLEEPER!r}, str(tmp / 'a.pid')), tmp)], stop_after=4.0)"
    )
    completed = subprocess.run([sys.executable, "-c", code], cwd=BACKEND_ROOT, capture_output=True, timeout=120)
    text = completed.stdout.decode(errors="replace")
    assert completed.returncode == 0, text
    assert "quick exited with code 0; the others keep running" in text
    (slow,) = _wait_files(tmp_path / "a.pid", timeout=1)
    assert _wait_dead(slow)


def test_child_environments_are_allowlisted():
    from app.dev import build_child_environment

    parent = {"PATH": "C:\\bin", "SYSTEMROOT": "C:\\Windows", "OPENAI_API_KEY": "sentinel-secret",
              "GITHUB_TOKEN": "sentinel-token", "STUDIO_DATA_ROOT": "C:\\data", "STUDIO_API_URL": "http://x",
              "STUDIO_SOMETHING_ELSE": "not a setting", "AWS_SECRET_ACCESS_KEY": "sentinel-aws"}
    python_env = build_child_environment("python", parent)
    node_env = build_child_environment("node", parent)
    for env in (python_env, node_env):
        assert not any("sentinel" in value for value in env.values())
        assert env["PATH"] == "C:\\bin" and env["SYSTEMROOT"] == "C:\\Windows"
        assert "STUDIO_SOMETHING_ELSE" not in env
    assert python_env["STUDIO_DATA_ROOT"] == "C:\\data" and "STUDIO_API_URL" not in python_env
    assert node_env == {"PATH": "C:\\bin", "SYSTEMROOT": "C:\\Windows", "STUDIO_API_URL": "http://x"}


def test_a_parent_secret_never_reaches_a_started_child(tmp_path):
    dump = (
        "import json,os,sys; json.dump(sorted(os.environ), open(sys.argv[1],'w')); "
        "open(sys.argv[2],'w').write(os.environ.get('OPENAI_API_KEY','absent'))"
    )
    code = (
        "import sys; from pathlib import Path; from app.dev import Command, run_children; "
        f"tmp = Path({str(tmp_path)!r}); exe = Path(sys.executable); "
        f"run_children([Command('dump', exe, ('-c', {dump!r}, str(tmp / 'keys.json'), str(tmp / 'secret.txt')), tmp)],"
        " stop_after=3.0)"
    )
    env = {**os.environ, "OPENAI_API_KEY": "sentinel-parent-secret", "STUDIO_DATA_ROOT": str(tmp_path / "data")}
    completed = subprocess.run([sys.executable, "-c", code], cwd=BACKEND_ROOT, env=env, capture_output=True,
                               timeout=120)
    assert completed.returncode == 0, completed.stdout.decode(errors="replace")
    import json

    keys = json.loads((tmp_path / "keys.json").read_text())
    assert (tmp_path / "secret.txt").read_text() == "absent"
    assert "OPENAI_API_KEY" not in keys and "STUDIO_DATA_ROOT" in keys
