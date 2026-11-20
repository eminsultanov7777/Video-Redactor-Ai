"""System endpoints: health, session bootstrap and diagnostics."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel

from app.config import APP_VERSION
from app.services import system

router = APIRouter(prefix="/api/v1", tags=["system"])


class HealthOut(BaseModel):
    status: str
    version: str


class SessionOut(BaseModel):
    token: str


class WorkerOut(BaseModel):
    online: bool
    worker_id: str | None
    pid: int | None
    last_seen_at: datetime | None


class DatabaseOut(BaseModel):
    path: str
    revision: str | None
    head: str
    ok: bool
    error: str | None


class DiskOut(BaseModel):
    data_root: str
    free_bytes: int
    #: DATA_ROOT ACL problems, assessed with the same permitted-SID policy as startup.
    root_access_warnings: list[str]
    #: Sensitive subfolder ACL problems, e.g. {"db": ["Everyone"]}.
    access_warnings: dict[str, list[str]]


class ToolsOut(BaseModel):
    ffmpeg: str | None
    ffprobe: str | None


class DiagnosticsOut(BaseModel):
    version: str
    database: DatabaseOut
    disk: DiskOut
    tools: ToolsOut
    worker: WorkerOut


@router.get("/health", response_model=HealthOut)
def health() -> HealthOut:
    return HealthOut(status="ok", version=APP_VERSION)


@router.get("/session", response_model=SessionOut)
def session(request: Request, response: Response) -> SessionOut:
    response.headers["Cache-Control"] = "no-store"
    return SessionOut(token=request.app.state.token)


@router.get("/worker", response_model=WorkerOut)
def worker(request: Request) -> WorkerOut:
    state = request.app.state
    status = system.worker_status(state.database, offline_after_seconds=state.settings.worker_offline_after_seconds)
    return WorkerOut(**status.__dict__)


@router.get("/diagnostics", response_model=DiagnosticsOut)
def diagnostics(request: Request) -> DiagnosticsOut:
    state = request.app.state
    status = system.worker_status(state.database, offline_after_seconds=state.settings.worker_offline_after_seconds)
    return DiagnosticsOut(
        version=APP_VERSION,
        database=DatabaseOut(**system.database_facts(state.layout)),
        disk=DiskOut(**system.disk_facts(state.layout)),
        tools=ToolsOut(ffmpeg=system.tool_path("ffmpeg"), ffprobe=system.tool_path("ffprobe")),
        worker=WorkerOut(**status.__dict__),
    )
