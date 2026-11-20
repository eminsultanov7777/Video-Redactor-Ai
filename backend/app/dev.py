"""Development launcher: ``python -m app.dev`` (used by ``scripts/dev.ps1``).

Prepares the database (creates it, or upgrades it after a verified backup), then
starts the API, the worker and the Vite dev server. Every child is created
inside one Windows Job Object with KILL_ON_JOB_CLOSE, atomically at process
creation (see :func:`app.runtime.process.spawn_in_job`), so no child can start a
grandchild outside the job. When this launcher exits for any reason, including
being killed, Windows closes the job and terminates everything in it.

Ctrl+C stops all children: each one gets Ctrl+Break in its own process group,
then anything still running after a grace period is killed with the job.

Children never inherit the launcher's whole environment. Each one gets an
explicit allowlist: the Windows basics every program needs, plus the studio's
own ``STUDIO_*`` settings for the Python processes and only ``STUDIO_API_URL``
for Vite. Unrelated API keys and tokens in the parent environment are not
passed on.
"""

from __future__ import annotations

from app.runtime.interpreter import require_supported_python

require_supported_python()

import os  # noqa: E402
import shutil  # noqa: E402
import signal  # noqa: E402
import sys  # noqa: E402
import time  # noqa: E402
from collections.abc import Mapping, Sequence  # noqa: E402
from dataclasses import dataclass  # noqa: E402
from pathlib import Path  # noqa: E402

from app.runtime.process import WindowsJobObject, _WindowsProcess, spawn_in_job  # noqa: E402

BACKEND_ROOT = Path(__file__).resolve().parents[1]
FRONTEND_ROOT = BACKEND_ROOT.parent / "frontend"
GRACE_SECONDS = 5.0


#: Variables every Windows program may need to start and find its folders. Nothing secret.
BASE_ENVIRONMENT = (
    "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "TEMP", "TMP",
    "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "LOCALAPPDATA", "APPDATA", "PROGRAMDATA",
    "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "COMMONPROGRAMFILES",
    "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS",
)
#: Extra variables for the frontend dev server.
VITE_ENVIRONMENT = ("STUDIO_API_URL",)


def studio_setting_variables() -> tuple[str, ...]:
    """The ``STUDIO_*`` names of the studio's (non-secret) settings."""
    from app.config import Settings

    return tuple(sorted(f"STUDIO_{name.upper()}" for name in Settings.model_fields))


def build_child_environment(kind: str, source: Mapping[str, str] | None = None) -> dict[str, str]:
    """An explicit environment for a dev child: ``kind`` is ``"python"`` or ``"node"``."""
    original = os.environ if source is None else source
    allowed = set(BASE_ENVIRONMENT)
    if kind == "python":
        allowed |= set(studio_setting_variables())
    elif kind == "node":
        allowed |= set(VITE_ENVIRONMENT)
    else:
        raise ValueError(f"unknown child kind {kind!r}")
    environment = {key: value for key, value in original.items() if key.upper() in allowed}
    if kind == "python":
        environment.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    return environment


@dataclass(frozen=True)
class Command:
    name: str
    executable: Path
    args: tuple[str, ...]
    cwd: Path
    #: ``"python"`` or ``"node"``; selects the environment allowlist.
    kind: str = "python"


@dataclass
class Started:
    command: Command
    process: _WindowsProcess
    reported: bool = False


def default_commands() -> list[Command]:
    python = Path(sys.executable)
    node = shutil.which("node")
    if node is None:
        raise SystemExit("node is not on PATH")
    vite = FRONTEND_ROOT / "node_modules" / "vite" / "bin" / "vite.js"
    if not vite.is_file():
        raise SystemExit(f"frontend dependencies are missing: run 'npm ci' in {FRONTEND_ROOT}")
    return [
        Command("api", python, ("-m", "app", "serve"), BACKEND_ROOT),
        Command("worker", python, ("-m", "app.worker"), BACKEND_ROOT),
        Command("vite", Path(node), (str(vite),), FRONTEND_ROOT, kind="node"),
    ]


def prepare_database() -> None:
    """Create the database, or bring an older one to head after a verified backup."""
    from app import cli

    status = cli.main(["db", "upgrade"]) if _database_exists() else cli.main(["db", "init"])
    if status != 0:
        raise SystemExit(status)


def _database_exists() -> bool:
    from app.config import Settings
    from app.storage.paths import DataLayout

    return DataLayout(Settings().data_root).database_path.exists()


def _ctrl_break(pid: int) -> None:
    try:
        os.kill(pid, signal.CTRL_BREAK_EVENT)
    except OSError:
        pass  # already gone


def run_children(
    commands: Sequence[Command], *, pid_file: Path | None = None, stop_after: float | None = None,
) -> int:
    """Start ``commands`` inside one job and supervise them until Ctrl+C (or ``stop_after`` seconds)."""
    if os.name != "nt":
        raise SystemExit("the development launcher is Windows-only")
    if pid_file is not None:
        pid_file.write_text(str(os.getpid()), encoding="utf-8")
    job = WindowsJobObject()
    started: list[Started] = []
    stdout_fd = sys.stdout.fileno()
    try:
        for command in commands:
            process = spawn_in_job(command.executable, list(command.args), command.cwd,
                                   build_child_environment(command.kind), stdout_fd, job)
            started.append(Started(command, process))
            print(f"started {command.name} (pid {process.pid})", flush=True)
        print("GTA VI Media Studio dev: open http://127.0.0.1:5173  (Ctrl+C stops everything)", flush=True)
        deadline = None if stop_after is None else time.monotonic() + stop_after
        while any(item.process.poll() is None for item in started):
            for item in started:
                code = item.process.poll()
                if code is not None and not item.reported:
                    item.reported = True
                    print(f"warning: {item.command.name} exited with code {code}; the others keep running",
                          flush=True)
            if deadline is not None and time.monotonic() >= deadline:
                break
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("stopping…", flush=True)
    finally:
        for item in started:
            if item.process.poll() is None:
                _ctrl_break(item.process.pid)
        grace_end = time.monotonic() + GRACE_SECONDS
        while time.monotonic() < grace_end and any(item.process.poll() is None for item in started):
            time.sleep(0.2)
        try:
            job.terminate()  # everything still in the job, including grandchildren
            job.wait_empty(10)
        finally:
            job.close()  # KILL_ON_JOB_CLOSE also covers the launcher itself being killed
            for item in started:
                item.process.close()
        print("dev processes stopped", flush=True)
    return 0


def main() -> int:
    prepare_database()
    return run_children(default_commands())


if __name__ == "__main__":
    raise SystemExit(main())
