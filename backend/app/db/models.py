"""SQLAlchemy models. The migrations create exactly this schema (a test compares them)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import CheckConstraint, Float, ForeignKey, Index, Integer, MetaData, String, Text, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from app.jobs.states import JobStatus, LogLevel, RetryPolicy, StepStatus, sql_in

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

UTC_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"
UTC_TEXT_LENGTH = 27


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def to_utc_text(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("naive datetimes are not stored; pass an aware UTC datetime")
    return value.astimezone(timezone.utc).strftime(UTC_FORMAT)


def from_utc_text(value: str) -> datetime:
    return datetime.strptime(value, UTC_FORMAT).replace(tzinfo=timezone.utc)


class UTCDateTime(TypeDecorator[datetime]):
    """Fixed-width ISO-8601 UTC text, so timestamps sort correctly in SQLite."""

    impl = String(UTC_TEXT_LENGTH)
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> str | None:
        return None if value is None else to_utc_text(value)

    def process_result_value(self, value: Any, dialect: Any) -> datetime | None:
        return None if value is None else from_utc_text(value)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


metadata = Base.metadata


class Setting(Base):
    """Non-secret user settings. Secrets are never stored in the database."""

    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value_json: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime)
    __table_args__ = (CheckConstraint("json_valid(value_json)", name="value_json_valid"),)


WORKER_STATUSES = ("running", "stopped")


class WorkerHeartbeat(Base):
    """Liveness of worker processes; the Dashboard derives online/offline from ``last_seen_at``."""

    __tablename__ = "worker_heartbeats"
    worker_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    pid: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16))
    version: Mapped[str] = mapped_column(String(32))
    started_at: Mapped[datetime] = mapped_column(UTCDateTime)
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime)
    __table_args__ = (CheckConstraint("status IN ('running', 'stopped')", name="status"),)


class Job(Base):
    """A unit of background work. The table is the queue (ADR-003)."""

    __tablename__ = "jobs"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    type: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24))
    #: Compare-and-set counter; every status change increments it.
    version: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    priority: Mapped[int] = mapped_column(Integer, server_default=text("100"))
    #: Owning project (foreign key added with the projects table in M3).
    project_id: Mapped[str | None] = mapped_column(String(40))
    payload_json: Mapped[str] = mapped_column(Text, server_default=text("'{}'"))
    result_json: Mapped[str | None] = mapped_column(Text)
    retry_policy: Mapped[str] = mapped_column(String(16))
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    max_attempts: Mapped[int] = mapped_column(Integer, server_default=text("3"))
    lease_owner: Mapped[str | None] = mapped_column(String(64))
    lease_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    heartbeat_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    progress: Mapped[float] = mapped_column(Float, server_default=text("0"))
    progress_note: Mapped[str | None] = mapped_column(String(200))
    cancel_requested: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    error_redacted: Mapped[str | None] = mapped_column(Text)
    retry_of: Mapped[str | None] = mapped_column(ForeignKey("jobs.id"))
    idempotency_key: Mapped[str | None] = mapped_column(String(128), unique=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    __table_args__ = (
        CheckConstraint(f"status IN ({sql_in(JobStatus)})", name="status"),
        CheckConstraint(f"retry_policy IN ({sql_in(RetryPolicy)})", name="retry_policy"),
        CheckConstraint("json_valid(payload_json)", name="payload_json_valid"),
        CheckConstraint("result_json IS NULL OR json_valid(result_json)", name="result_json_valid"),
        CheckConstraint("attempts >= 0 AND max_attempts >= 1", name="attempts"),
        CheckConstraint("progress >= 0 AND progress <= 1", name="progress_range"),
        CheckConstraint("cancel_requested IN (0, 1)", name="cancel_requested_bool"),
        CheckConstraint("status <> 'running' OR (lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL)",
                        name="running_has_lease"),
        Index(None, "status", "priority", "created_at"),
        Index(None, "created_at"),
    )


class JobStep(Base):
    """A named, checkpointed step of a job; a succeeded step with a matching output hash is skipped on resume."""

    __tablename__ = "job_steps"
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id"), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(16))
    #: Output path relative to the data root; NULL for steps without a file output.
    output_path: Mapped[str | None] = mapped_column(Text)
    sha256: Mapped[str | None] = mapped_column(String(64))
    size_bytes: Mapped[int | None] = mapped_column(Integer)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    __table_args__ = (
        CheckConstraint(f"status IN ({sql_in(StepStatus)})", name="status"),
        CheckConstraint("(output_path IS NULL) = (sha256 IS NULL)", name="output_hash_pair"),
    )


class JobLog(Base):
    """Redacted job log lines; ``id`` is the polling cursor."""

    __tablename__ = "job_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id"))
    ts: Mapped[datetime] = mapped_column(UTCDateTime)
    level: Mapped[str] = mapped_column(String(8))
    message_redacted: Mapped[str] = mapped_column(Text)
    __table_args__ = (
        CheckConstraint(f"level IN ({sql_in(LogLevel)})", name="level"),
        Index(None, "job_id", "id"),
    )
