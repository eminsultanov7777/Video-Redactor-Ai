"""Job handlers available in M1.

* ``system.backup`` — a verified database backup (user-startable).
* ``demo.steps`` / ``demo.no_retry`` / ``demo.verify`` — development and test
  jobs that show steps, progress, an optional child process, and how each retry
  policy behaves after an interruption. Registered only with
  ``STUDIO_ENABLE_DEMO_JOBS=1``.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.db.backup import create_backup
from app.jobs.runtime import JobContext


async def backup_database(ctx: JobContext) -> dict[str, Any]:
    if ctx.payload:
        raise ValueError("system.backup takes no input")
    report: dict[str, Any] = {}

    async def make_backup(_path: Path | None) -> None:
        result = await asyncio.to_thread(create_backup, ctx.layout.database_path, ctx.layout.folder("backups"))
        report.update(
            path=Path(result.path).resolve().relative_to(ctx.layout.root).as_posix(),
            sha256=result.sha256, size_bytes=result.size_bytes, revision=result.revision,
        )
        await ctx.log(f"verified backup written to {report['path']}")

    await ctx.step("backup", make_backup)
    if not report:  # the step had already succeeded in an earlier attempt
        report["note"] = "backup completed in an earlier attempt"
    return report


class DemoInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    steps: int = Field(default=3, ge=1, le=10)
    step_seconds: float = Field(default=1.0, ge=0, le=60)
    #: Run a child process for this many seconds during the second step (0 = no child).
    child_seconds: float = Field(default=0, ge=0, le=120)
    #: Raise an error in this step (1-based), to demonstrate a failed job.
    fail_at_step: int | None = Field(default=None, ge=1, le=10)


CHILD_CODE = "import os,sys,time; open(sys.argv[1],'w').write(str(os.getpid())); time.sleep(float(sys.argv[2]))"


async def demo_steps(ctx: JobContext) -> dict[str, Any]:
    try:
        options = DemoInput.model_validate(ctx.payload)
    except ValidationError as exc:
        raise ValueError(f"invalid demo input: {exc.error_count()} problem(s)") from None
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
    return {"steps": options.steps}
