"""Job handlers available in M1, with their strict input and result models.

* ``system.backup`` - a verified database backup (user-startable).
* ``demo.steps`` / ``demo.no_retry`` / ``demo.verify`` - development and test
  jobs that show steps, progress, an optional child process, and how each retry
  policy behaves after an interruption. Registered only with
  ``STUDIO_ENABLE_DEMO_JOBS=1``.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from app.db.backup import create_backup, verify_backup
from app.jobs.runtime import JobContext

SHA256_PATTERN = r"^[0-9a-f]{64}$"


class BackupResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Backup file relative to the data root, e.g. ``backups/studio-...sqlite``.
    path: str = Field(pattern=r"^backups/[A-Za-z0-9._-]+\.sqlite$")
    sha256: str = Field(pattern=SHA256_PATTERN)
    size_bytes: int = Field(ge=0)
    #: True when a verified backup from an earlier attempt of this job was reused.
    reused: bool


def _produce_backup(ctx: JobContext) -> Path:
    report = create_backup(ctx.layout.database_path, ctx.layout.folder("backups"))
    return Path(report.path)


async def backup_database(ctx: JobContext) -> BackupResult:
    async def produce() -> Path:
        # A backup cannot be interrupted midway: run it to completion even if a stop is requested.
        path = await ctx.run_blocking(_produce_backup, ctx)
        await ctx.log(f"verified backup written to {path.resolve().relative_to(ctx.layout.root).as_posix()}")
        return path

    path, digest, size, reused = await ctx.artifact_step("backup", produce, verify=verify_backup)
    return BackupResult(path=path.resolve().relative_to(ctx.layout.root).as_posix(), sha256=digest,
                        size_bytes=size, reused=reused)


class DemoInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    steps: int = Field(default=3, ge=1, le=10)
    step_seconds: float = Field(default=1.0, ge=0, le=60)
    #: Run a child process for this many seconds during the second step (0 = no child).
    child_seconds: float = Field(default=0, ge=0, le=120)
    #: Raise an error in this step (1-based), to demonstrate a failed job.
    fail_at_step: int | None = Field(default=None, ge=1, le=10)


class DemoResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    steps: int = Field(ge=1, le=10)


CHILD_CODE = "import os,sys,time; open(sys.argv[1],'w').write(str(os.getpid())); time.sleep(float(sys.argv[2]))"


async def demo_steps(ctx: JobContext) -> DemoResult:
    options = DemoInput.model_validate(ctx.payload)
    runs = ctx.directory / "runs.log"  # demo-only record of which steps actually executed

    for number in range(1, options.steps + 1):
        name = f"step-{number}"

        async def action(path: Path | None, number: int = number, name: str = name) -> None:
            with runs.open("a", encoding="utf-8") as handle:
                handle.write(name + "\n")
            if options.fail_at_step == number:
                raise RuntimeError(f"demo failure requested at step {number}")
            if number == 2 and options.child_seconds > 0:
                await ctx.run_process(
                    Path(sys.executable), ["-c", CHILD_CODE, str(ctx.directory / "child.pid"),
                                           str(options.child_seconds)],
                    timeout_seconds=options.child_seconds + 60, log_name="child.log",
                )
            await asyncio.sleep(options.step_seconds)
            assert path is not None
            path.write_text(f"{name} output\n", encoding="utf-8")

        await ctx.step(name, action, output=f"{name}.txt")
        await ctx.progress(number / options.steps, f"{number} of {options.steps} steps done")
    return DemoResult(steps=options.steps)
