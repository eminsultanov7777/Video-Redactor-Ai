"""SQLAlchemy models. The migrations create exactly this schema (a test compares them)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    CHAR, CheckConstraint, Float, ForeignKey, Index, Integer, LargeBinary, MetaData, String, Text,
    UniqueConstraint, text,
)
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


def _sql_values(values: tuple[str, ...]) -> str:
    return ", ".join("'" + value.replace("'", "''") + "'" for value in values)


#: Project lifecycle (M3.0). Archive is explicit and reversible; projects are never deleted.
PROJECT_STATUSES = ("active", "archived")
#: ``legacy_unresolved`` marks a placeholder created by migration 0005 for a ``project_id`` value that
#: existed before the projects table; its ID is that exact legacy value. The origin never changes.
PROJECT_ORIGINS = ("user", "legacy_unresolved")
PROJECT_FORMATS = ("short", "long_form")
#: Canonical lowercase UUID text (8-4-4-4-12 hex), enforced in SQL for ``projects.public_id``.
_HEX = "[0-9a-f]"
PUBLIC_ID_GLOB = "-".join(_HEX * n for n in (8, 4, 4, 4, 12))


class Project(Base):
    """A content workspace that owns jobs and AI usage attribution. Never deleted (no delete path, RESTRICT FKs)."""

    __tablename__ = "projects"
    #: Internal key referenced by ``jobs``/``ai_usage``: a UUID for new projects, the exact pre-existing
    #: value for ``legacy_unresolved`` placeholders. Immutable and never used in API paths or cursors.
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    #: Path-safe public identifier exposed as the API resource ``id`` (not the foreign key). Always the
    #: UUIDv5 of ``id`` under a fixed namespace, so restores and migration replays reproduce it.
    public_id: Mapped[str] = mapped_column(String(36), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(16))
    origin: Mapped[str] = mapped_column(String(24))
    default_format: Mapped[str | None] = mapped_column(String(16))
    default_language: Mapped[str | None] = mapped_column(String(35))
    #: Optimistic-concurrency counter; every change increments it.
    version: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime)
    archived_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    __table_args__ = (
        CheckConstraint("length(name) BETWEEN 1 AND 200", name="name_length"),
        CheckConstraint(f"status IN ({_sql_values(PROJECT_STATUSES)})", name="status"),
        CheckConstraint(f"origin IN ({_sql_values(PROJECT_ORIGINS)})", name="origin"),
        CheckConstraint(
            f"default_format IS NULL OR default_format IN ({_sql_values(PROJECT_FORMATS)})",
            name="default_format",
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint("(status = 'archived') = (archived_at IS NOT NULL)", name="archived_at_consistency"),
        CheckConstraint(f"length(public_id) = 36 AND public_id GLOB '{PUBLIC_ID_GLOB}'", name="public_id_format"),
        Index(None, "status", "created_at"),
    )


#: Research source provenance categories (M3.0-B; Codex M3 blueprint §5).
SOURCE_CATEGORIES = ("official", "licensed", "user_provided", "secondary", "unknown")
SOURCE_STATUSES = ("active", "archived")
#: Captured content is UTF-8 text in this batch; ``text/html`` is stored as data and never rendered.
SNAPSHOT_CONTENT_TYPES = ("text/plain", "text/markdown", "text/html", "application/json")
SNAPSHOT_CAPTURE_METHODS = ("manual",)
SNAPSHOT_MAX_BYTES = 1_000_000
_SHA256_GLOB = "[0-9a-f]" * 64
_IDEMPOTENCY_PAIR = "({key} IS NULL) = ({digest} IS NULL)"
_DIGEST_FORMAT = "{column} IS NULL OR (length({column}) = 64 AND {column} GLOB '" + _SHA256_GLOB + "')"


class Source(Base):
    """A research source admitted to a project (M3.0-B). Never deleted; provenance columns are immutable.

    ``id`` is internal. The API uses ``public_id``. Triggers created by migration 0007 refuse DELETE and any
    UPDATE of the provenance/identity columns; only the lifecycle columns change.
    """

    __tablename__ = "sources"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(36), unique=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="RESTRICT"))
    title: Mapped[str] = mapped_column(String(300))
    url: Mapped[str | None] = mapped_column(String(2048))
    source_category: Mapped[str] = mapped_column(String(24))
    publisher: Mapped[str | None] = mapped_column(String(300))
    author: Mapped[str | None] = mapped_column(String(300))
    #: ``YYYY-MM-DD`` when known; NULL otherwise (never invented).
    published_on: Mapped[str | None] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(16))
    version: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime)
    archived_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    admission_idempotency_key: Mapped[str | None] = mapped_column(String(128), unique=True)
    admission_request_sha256: Mapped[str | None] = mapped_column(String(64))
    __table_args__ = (
        CheckConstraint(f"length(public_id) = 36 AND public_id GLOB '{PUBLIC_ID_GLOB}'", name="public_id_format"),
        CheckConstraint("length(title) BETWEEN 1 AND 300", name="title_length"),
        CheckConstraint("url IS NULL OR (length(url) BETWEEN 1 AND 2048 AND "
                        "(url GLOB 'http://?*' OR url GLOB 'https://?*'))", name="url_scheme"),
        CheckConstraint(f"source_category IN ({_sql_values(SOURCE_CATEGORIES)})", name="source_category"),
        CheckConstraint("publisher IS NULL OR length(publisher) BETWEEN 1 AND 300", name="publisher_length"),
        CheckConstraint("author IS NULL OR length(author) BETWEEN 1 AND 300", name="author_length"),
        CheckConstraint("published_on IS NULL OR published_on GLOB "
                        "'[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'", name="published_on_format"),
        CheckConstraint(f"status IN ({_sql_values(SOURCE_STATUSES)})", name="status"),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint("(status = 'archived') = (archived_at IS NOT NULL)", name="archived_at_consistency"),
        CheckConstraint(_IDEMPOTENCY_PAIR.format(key="admission_idempotency_key", digest="admission_request_sha256"),
                        name="admission_idempotency_pair"),
        CheckConstraint(_DIGEST_FORMAT.format(column="admission_request_sha256"),
                        name="admission_request_sha256_format"),
        Index(None, "project_id", "created_at"),
    )


class SourceSnapshot(Base):
    """An immutable captured version of a source's content (M3.0-B).

    ``content`` holds the exact UTF-8 bytes submitted; ``sha256`` and ``size_bytes`` are computed by the backend.
    Triggers created by migration 0007 refuse every UPDATE and DELETE.
    """

    __tablename__ = "source_snapshots"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(36), unique=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="RESTRICT"))
    version: Mapped[int] = mapped_column(Integer)
    captured_at: Mapped[datetime] = mapped_column(UTCDateTime)
    capture_method: Mapped[str] = mapped_column(String(16))
    content_type: Mapped[str] = mapped_column(String(32))
    content: Mapped[bytes] = mapped_column(LargeBinary)
    size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    #: When the user obtained the content (user-supplied provenance); NULL when not given.
    retrieved_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    capture_note: Mapped[str | None] = mapped_column(String(1000))
    idempotency_key: Mapped[str | None] = mapped_column(String(128), unique=True)
    request_sha256: Mapped[str | None] = mapped_column(String(64))
    __table_args__ = (
        CheckConstraint(f"length(public_id) = 36 AND public_id GLOB '{PUBLIC_ID_GLOB}'", name="public_id_format"),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint(f"capture_method IN ({_sql_values(SNAPSHOT_CAPTURE_METHODS)})", name="capture_method"),
        CheckConstraint(f"content_type IN ({_sql_values(SNAPSHOT_CONTENT_TYPES)})", name="content_type"),
        CheckConstraint(f"typeof(content) = 'blob' AND size_bytes = length(content) AND "
                        f"size_bytes BETWEEN 1 AND {SNAPSHOT_MAX_BYTES}", name="content_size"),
        CheckConstraint(f"length(sha256) = 64 AND sha256 GLOB '{_SHA256_GLOB}'", name="sha256_format"),
        CheckConstraint("capture_note IS NULL OR length(capture_note) BETWEEN 1 AND 1000", name="capture_note_length"),
        CheckConstraint(_IDEMPOTENCY_PAIR.format(key="idempotency_key", digest="request_sha256"),
                        name="idempotency_pair"),
        CheckConstraint(_DIGEST_FORMAT.format(column="request_sha256"), name="request_sha256_format"),
        UniqueConstraint("source_id", "version"),
    )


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
    #: Owning project; NULL is unassigned/system work. RESTRICT: a referenced project cannot be deleted.
    project_id: Mapped[str | None] = mapped_column(ForeignKey("projects.id", ondelete="RESTRICT"))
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
        Index(None, "project_id", "created_at"),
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


# AI gateway registry values are deliberately bounded. Changing one of these sets
# is a schema migration decision, not an invitation to persist arbitrary strings.
AI_PROVIDER_TEST_STATUSES = ("succeeded", "failed")
AI_MODEL_AVAILABILITY = ("available", "unavailable", "unknown")
AI_MODEL_METADATA_SOURCES = ("curated", "provider_metadata")
AI_USAGE_OUTCOMES = ("started", "succeeded", "failed", "cancelled", "timeout", "unknown")
AI_USAGE_SOURCES = ("provider_reported", "unavailable")
AI_COST_SOURCES = ("configured_price", "provider_reported", "unavailable")
#: The only purpose whose ledger rows may omit a model: a provider connectivity probe that
#: authenticates without generation (M2 Batch 6).
AI_MODEL_LESS_PURPOSE = "provider_test"


_CURRENCY_CHECK = "{column} IS NULL OR {column} GLOB '[A-Z][A-Z][A-Z]'"
_PRICE_COMPONENTS = (
    "input_price_nano_units_per_million",
    "output_price_nano_units_per_million",
    "cached_input_price_nano_units_per_million",
)


class AIProvider(Base):
    """Non-secret provider configuration and opaque OS credential reference."""

    __tablename__ = "ai_providers"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    enabled: Mapped[int] = mapped_column(Integer)
    config_json: Mapped[str] = mapped_column(Text)
    #: UUID hex only; never a Credential Manager target name or credential value.
    secret_ref: Mapped[str | None] = mapped_column(String(32), unique=True)
    key_updated_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_test_status: Mapped[str | None] = mapped_column(String(16))
    last_tested_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_test_error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime)
    __table_args__ = (
        CheckConstraint("enabled IN (0, 1)", name="enabled_bool"),
        CheckConstraint("json_valid(config_json)", name="config_json_valid"),
        CheckConstraint(
            "secret_ref IS NULL OR (length(secret_ref) = 32 AND secret_ref NOT GLOB '*[^0-9a-f]*')",
            name="secret_ref_opaque_uuid_hex",
        ),
        CheckConstraint(
            f"last_test_status IS NULL OR last_test_status IN ({_sql_values(AI_PROVIDER_TEST_STATUSES)})",
            name="last_test_status",
        ),
        CheckConstraint(
            "(last_test_status IS NULL AND last_tested_at IS NULL AND last_test_error_code IS NULL) OR "
            "(last_test_status = 'succeeded' AND last_tested_at IS NOT NULL AND last_test_error_code IS NULL) OR "
            "(last_test_status = 'failed' AND last_tested_at IS NOT NULL AND last_test_error_code IS NOT NULL)",
            name="last_test_error_consistency",
        ),
    )


class AIModel(Base):
    """Curated provider model metadata and optional fixed-point price catalog."""

    __tablename__ = "ai_models"
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    provider_id: Mapped[str] = mapped_column(ForeignKey("ai_providers.id"))
    provider_model_id: Mapped[str] = mapped_column(String(256))
    display_name: Mapped[str] = mapped_column(String(256))
    enabled: Mapped[int] = mapped_column(Integer)
    availability: Mapped[str] = mapped_column(String(16))
    capabilities_json: Mapped[str] = mapped_column(Text)
    context_limit: Mapped[int | None] = mapped_column(Integer)
    max_output_tokens: Mapped[int | None] = mapped_column(Integer)
    metadata_source: Mapped[str] = mapped_column(String(32))
    last_validated_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    #: Integer nano-currency-units per 1,000,000 tokens; NULL means unknown.
    input_price_nano_units_per_million: Mapped[int | None] = mapped_column(Integer)
    output_price_nano_units_per_million: Mapped[int | None] = mapped_column(Integer)
    cached_input_price_nano_units_per_million: Mapped[int | None] = mapped_column(Integer)
    price_currency: Mapped[str | None] = mapped_column(CHAR(3))
    price_source: Mapped[str | None] = mapped_column(String(128))
    price_effective_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    __table_args__ = (
        CheckConstraint("enabled IN (0, 1)", name="enabled_bool"),
        CheckConstraint(
            f"availability IN ({_sql_values(AI_MODEL_AVAILABILITY)})", name="availability",
        ),
        CheckConstraint("json_valid(capabilities_json)", name="capabilities_json_valid"),
        CheckConstraint("context_limit IS NULL OR context_limit >= 0", name="context_limit_nonnegative"),
        CheckConstraint("max_output_tokens IS NULL OR max_output_tokens >= 0", name="max_output_tokens_nonnegative"),
        CheckConstraint(
            f"metadata_source IN ({_sql_values(AI_MODEL_METADATA_SOURCES)})", name="metadata_source",
        ),
        *(CheckConstraint(f"{column} IS NULL OR {column} >= 0", name=f"{column}_nonnegative")
          for column in _PRICE_COMPONENTS),
        CheckConstraint(_CURRENCY_CHECK.format(column="price_currency"), name="price_currency_format"),
        CheckConstraint(
            "(input_price_nano_units_per_million IS NULL AND "
            "output_price_nano_units_per_million IS NULL AND "
            "cached_input_price_nano_units_per_million IS NULL AND price_currency IS NULL AND "
            "price_source IS NULL AND price_effective_at IS NULL) OR "
            "((input_price_nano_units_per_million IS NOT NULL OR "
            "output_price_nano_units_per_million IS NOT NULL OR "
            "cached_input_price_nano_units_per_million IS NOT NULL) AND price_currency IS NOT NULL AND "
            "price_source IS NOT NULL AND length(price_source) > 0 AND price_effective_at IS NOT NULL)",
            name="price_metadata_consistency",
        ),
        UniqueConstraint("provider_id", "provider_model_id"),
        Index(None, "provider_id", "enabled"),
    )


class AIDefault(Base):
    """Optional single configured model; absence intentionally means unconfigured."""

    __tablename__ = "ai_defaults"
    singleton_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    model_id: Mapped[str] = mapped_column(ForeignKey("ai_models.id"))
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime)
    __table_args__ = (CheckConstraint("singleton_id = 1", name="singleton"),)


class AIUsage(Base):
    """Durable one-row-per-outbound-attempt accounting ledger; no prompt content."""

    __tablename__ = "ai_usage"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True)
    provider_id: Mapped[str] = mapped_column(ForeignKey("ai_providers.id"))
    #: Required for every purpose except ``provider_test`` (model-less connectivity probe).
    model_id: Mapped[str | None] = mapped_column(ForeignKey("ai_models.id"))
    provider_request_id: Mapped[str | None] = mapped_column(String(256))
    requested_at: Mapped[datetime] = mapped_column(UTCDateTime)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    outcome: Mapped[str] = mapped_column(String(16))
    error_category: Mapped[str | None] = mapped_column(String(32))
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    cached_input_tokens: Mapped[int | None] = mapped_column(Integer)
    usage_source: Mapped[str] = mapped_column(String(24))
    #: Integer billionths (10^-9) of currency; NULL means unknown, not zero.
    cost_nano_units: Mapped[int | None] = mapped_column(Integer)
    currency: Mapped[str | None] = mapped_column(CHAR(3))
    cost_source: Mapped[str] = mapped_column(String(24))
    #: Immutable dispatch-time snapshot; rates are integer nano-units per million tokens.
    price_input_nano_units_per_million: Mapped[int | None] = mapped_column(Integer)
    price_output_nano_units_per_million: Mapped[int | None] = mapped_column(Integer)
    price_cached_input_nano_units_per_million: Mapped[int | None] = mapped_column(Integer)
    price_currency: Mapped[str | None] = mapped_column(CHAR(3))
    price_effective_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    price_source: Mapped[str | None] = mapped_column(String(128))
    job_id: Mapped[str | None] = mapped_column(ForeignKey("jobs.id"))
    project_id: Mapped[str | None] = mapped_column(ForeignKey("projects.id", ondelete="RESTRICT"))
    purpose: Mapped[str] = mapped_column(String(64))
    gateway_request_id: Mapped[str] = mapped_column(String(64))

    @property
    def total_tokens(self) -> int | None:
        """Derived count when both provider-reported components are known; never stored as a second fact."""
        if self.input_tokens is None or self.output_tokens is None:
            return None
        return self.input_tokens + self.output_tokens

    __table_args__ = (
        CheckConstraint(f"outcome IN ({_sql_values(AI_USAGE_OUTCOMES)})", name="outcome"),
        CheckConstraint(
            f"model_id IS NOT NULL OR purpose = '{AI_MODEL_LESS_PURPOSE}'",
            name="model_required_except_provider_test",
        ),
        CheckConstraint(
            "(outcome = 'started' AND completed_at IS NULL) OR "
            "(outcome <> 'started' AND completed_at IS NOT NULL)",
            name="outcome_completion_consistency",
        ),
        CheckConstraint(
            "input_tokens IS NULL OR input_tokens >= 0", name="input_tokens_nonnegative",
        ),
        CheckConstraint(
            "output_tokens IS NULL OR output_tokens >= 0", name="output_tokens_nonnegative",
        ),
        CheckConstraint(
            "cached_input_tokens IS NULL OR cached_input_tokens >= 0", name="cached_input_tokens_nonnegative",
        ),
        CheckConstraint(f"usage_source IN ({_sql_values(AI_USAGE_SOURCES)})", name="usage_source"),
        CheckConstraint(
            "(usage_source = 'unavailable' AND input_tokens IS NULL AND output_tokens IS NULL AND "
            "cached_input_tokens IS NULL) OR (usage_source = 'provider_reported' AND "
            "(input_tokens IS NOT NULL OR output_tokens IS NOT NULL OR cached_input_tokens IS NOT NULL))",
            name="usage_source_counts_consistency",
        ),
        CheckConstraint("cost_nano_units IS NULL OR cost_nano_units >= 0", name="cost_nonnegative"),
        CheckConstraint(_CURRENCY_CHECK.format(column="currency"), name="currency_format"),
        CheckConstraint(f"cost_source IN ({_sql_values(AI_COST_SOURCES)})", name="cost_source"),
        *(CheckConstraint(f"{column} IS NULL OR {column} >= 0", name=f"{column}_nonnegative")
          for column in (
              "price_input_nano_units_per_million",
              "price_output_nano_units_per_million",
              "price_cached_input_nano_units_per_million",
          )),
        CheckConstraint(_CURRENCY_CHECK.format(column="price_currency"), name="price_currency_format"),
        CheckConstraint(
            "(price_input_nano_units_per_million IS NULL AND price_output_nano_units_per_million IS NULL AND "
            "price_cached_input_nano_units_per_million IS NULL AND price_currency IS NULL AND "
            "price_effective_at IS NULL AND price_source IS NULL) OR "
            "((price_input_nano_units_per_million IS NOT NULL OR price_output_nano_units_per_million IS NOT NULL OR "
            "price_cached_input_nano_units_per_million IS NOT NULL) AND price_currency IS NOT NULL AND "
            "price_effective_at IS NOT NULL AND price_source IS NOT NULL AND length(price_source) > 0)",
            name="price_snapshot_consistency",
        ),
        CheckConstraint(
            "(cost_source = 'unavailable' AND cost_nano_units IS NULL AND currency IS NULL) OR "
            "(cost_source IN ('configured_price', 'provider_reported') AND cost_nano_units IS NOT NULL AND "
            "currency IS NOT NULL)",
            name="cost_source_consistency",
        ),
        CheckConstraint(
            "cost_source <> 'configured_price' OR (price_currency IS NOT NULL AND price_effective_at IS NOT NULL "
            "AND price_source IS NOT NULL AND currency = price_currency)",
            name="configured_cost_has_price_snapshot",
        ),
        Index(None, "requested_at"),
        Index(None, "provider_id", "requested_at"),
        Index(None, "job_id", "requested_at"),
        Index(None, "project_id", "requested_at"),
    )
