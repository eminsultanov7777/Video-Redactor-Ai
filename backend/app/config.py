"""Non-secret application settings.

Settings come from ``STUDIO_*`` environment variables with safe defaults; no
measured host values are required to start. Secrets are never settings: they
live in the OS credential store (milestone M2).
"""

from __future__ import annotations

import os
from pathlib import Path

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

#: The API only ever binds to loopback; this is not configurable.
API_HOST = "127.0.0.1"
APP_NAME = "GTA VI Media Studio"
APP_VERSION = "0.1.0"


def default_data_root() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base) / "GTA6MediaStudio"
    return Path.home() / ".gta6-media-studio"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="STUDIO_", extra="ignore", frozen=True)

    data_root: Path = Field(default_factory=default_data_root)
    api_port: int = Field(default=8765, ge=1024, le=65535)
    #: Extra browser origins allowed besides the API's own origin (the Vite dev server).
    dev_origins: tuple[str, ...] = ("http://127.0.0.1:5173", "http://localhost:5173")
    worker_heartbeat_seconds: float = Field(default=5.0, gt=0, le=60)
    worker_offline_after_seconds: float = Field(default=15.0, gt=0, le=600)
    #: Concurrent media/disk-heavy jobs (FFmpeg, transcription, backups).
    worker_heavy_slots: int = Field(default=1, ge=1, le=4)
    #: Concurrent light jobs (AI calls, metadata, I/O).
    worker_light_slots: int = Field(default=2, ge=1, le=16)
    job_lease_seconds: float = Field(default=60.0, ge=1, le=3600)
    job_heartbeat_seconds: float = Field(default=15.0, gt=0, le=600)
    #: Enables the demo.steps job type (development and tests only).
    enable_demo_jobs: bool = False
    #: Enables the destructive ``ai.credential_cleanup`` job (``STUDIO_ENABLE_CREDENTIAL_CLEANUP=1``).
    #: Off by default until the cross-session ownership-lock verification (a release gate) has passed.
    #: Ownership protection, the read-only credential inventory and every other AI function stay
    #: enabled either way.
    enable_credential_cleanup: bool = False
    #: M3.1 AI workflows (``STUDIO_ENABLE_AI_WORKFLOWS``). Off by default: while off, the workflow job types are not
    #: registered and the authorization and stage-start routes return 409. Turning it on is a recorded owner decision
    #: (M3.1 spec §2); M3.1-A has no stage handlers at all, so stage starts stay refused either way.
    enable_ai_workflows: bool = False
    #: Largest accepted HTTP request body, counted over the bytes actually received (chunked bodies included), before
    #: any JSON parsing. The largest legitimate body is a 10 MB file snapshot in base64 (about 13.4 MB).
    max_request_body_bytes: int = Field(default=16 * 1024 * 1024, ge=64 * 1024, le=64 * 1024 * 1024)

    @field_validator("data_root")
    @classmethod
    def _absolute_data_root(cls, value: Path) -> Path:
        value = value.expanduser()
        if not value.is_absolute():
            raise ValueError("STUDIO_DATA_ROOT must be an absolute path")
        if str(value).startswith(("\\\\", "//")):
            raise ValueError("STUDIO_DATA_ROOT cannot be a network (UNC) path")
        return value

    @model_validator(mode="after")
    def _heartbeat_inside_lease(self) -> "Settings":
        if self.job_heartbeat_seconds * 2 > self.job_lease_seconds:
            raise ValueError("STUDIO_JOB_HEARTBEAT_SECONDS must be at most half of STUDIO_JOB_LEASE_SECONDS")
        return self

    @property
    def api_origin(self) -> str:
        return f"http://{API_HOST}:{self.api_port}"
