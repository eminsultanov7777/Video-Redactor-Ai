"""Health and diagnostics facts for the Dashboard and Settings → Diagnostics."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select

from app.db.engine import Database
from app.db.models import WorkerHeartbeat, utc_now
from app.db.schema import current_revision, head_revision
from app.storage.paths import DataLayout, free_disk_bytes


@dataclass(frozen=True)
class WorkerStatus:
    online: bool
    worker_id: str | None
    pid: int | None
    last_seen_at: datetime | None


def worker_status(database: Database, *, offline_after_seconds: float, now: datetime | None = None) -> WorkerStatus:
    """The most recently seen worker; online when it is running and its heartbeat is fresh."""
    moment = now or utc_now()
    with database.read() as session:
        row = session.scalars(select(WorkerHeartbeat).order_by(WorkerHeartbeat.last_seen_at.desc()).limit(1)).first()
    if row is None:
        return WorkerStatus(False, None, None, None)
    fresh = moment - row.last_seen_at <= timedelta(seconds=offline_after_seconds)
    return WorkerStatus(row.status == "running" and fresh, row.worker_id, row.pid, row.last_seen_at)


def tool_path(name: str) -> str | None:
    return shutil.which(name)


def database_facts(layout: DataLayout) -> dict[str, object]:
    try:
        revision = current_revision(layout.database_path)
    except Exception as exc:  # reported to the user, never raised from diagnostics
        return {"path": str(layout.database_path), "revision": None, "head": head_revision(),
                "ok": False, "error": type(exc).__name__}
    head = head_revision()
    return {"path": str(layout.database_path), "revision": revision, "head": head, "ok": revision == head,
            "error": None}


def disk_facts(layout: DataLayout) -> dict[str, object]:
    try:
        warnings = layout.access_warnings()
    except OSError:
        warnings = {"data root": ["access list could not be read"]}
    return {
        "data_root": str(layout.root),
        "free_bytes": free_disk_bytes(layout.root),
        "root_access_warnings": layout.root_access_warnings(),
        "access_warnings": warnings,
    }
