"""Environment-backed settings with fail-closed global and per-format limits."""

from __future__ import annotations

import os
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


DEFAULT_DATA_ROOT = Path(r"C:\GTA6CF")
FORMAT_NAMES = ("shorts", "longform")
LIMIT_ENV_NAMES = (
    "MIN_FREE_SPACE_BYTES", "MAX_RECOVERY_ATTEMPTS", "WORKER_CONCURRENCY", "HEAVY_MEDIA_CONCURRENCY",
    "SHORTS_STAGE_TIMEOUT_SECONDS", "SHORTS_DISK_RESERVATION_BYTES",
    "LONGFORM_STAGE_TIMEOUT_SECONDS", "LONGFORM_DISK_RESERVATION_BYTES",
)


def _env_files_for_data_root() -> tuple[Path, ...]:
    """Find the root-local dotenv file without placing secrets in the repository."""
    process_root = os.environ.get("DATA_ROOT")
    bootstrap_root = Path(process_root).expanduser() if process_root else DEFAULT_DATA_ROOT
    first = bootstrap_root / "secrets" / ".env"
    files: list[Path] = [first] if first.is_file() else []

    # Support a DATA_ROOT value inside the bootstrap dotenv file. If the new
    # root has its own secrets file, load it last; process environment still wins.
    if not process_root and first.is_file():
        configured_root = dotenv_values(first).get("DATA_ROOT")
        if configured_root:
            second = Path(configured_root).expanduser() / "secrets" / ".env"
            if second != first and second.is_file():
                files.append(second)
    return tuple(files)


def configured_limit_inputs() -> dict[str, str | None]:
    """Return only non-secret limit inputs, preserving missing values as null."""
    values: dict[str, str | None] = {}
    for env_file in _env_files_for_data_root():
        for key, value in dotenv_values(env_file).items():
            if key in LIMIT_ENV_NAMES:
                values[key] = value
    for key in LIMIT_ENV_NAMES:
        if key in os.environ:
            values[key] = os.environ[key]
    return {key: values.get(key) for key in LIMIT_ENV_NAMES}


def configured_data_root_input() -> str:
    """Return DATA_ROOT using process-env-over-dotenv precedence, without side effects."""
    value: str | None = None
    for env_file in _env_files_for_data_root():
        parsed = dotenv_values(env_file).get("DATA_ROOT")
        if parsed is not None:
            value = parsed
    return os.environ.get("DATA_ROOT", value if value is not None else str(DEFAULT_DATA_ROOT))


class RuntimeSettings(BaseSettings):
    """Settings whose global safety limits are mandatory and explicitly supplied."""

    model_config = SettingsConfigDict(
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=True,
        validate_default=True,
    )

    data_root: Path = Field(default=DEFAULT_DATA_ROOT, validation_alias="DATA_ROOT")
    min_free_space_bytes: int = Field(validation_alias="MIN_FREE_SPACE_BYTES")
    max_recovery_attempts: int = Field(validation_alias="MAX_RECOVERY_ATTEMPTS")
    worker_concurrency: int = Field(validation_alias="WORKER_CONCURRENCY")
    heavy_media_concurrency: int = Field(validation_alias="HEAVY_MEDIA_CONCURRENCY")

    # Format values are parsed independently so a bad profile disables only
    # that format, as required by the host contract.
    shorts_stage_timeout_seconds: str | None = Field(default=None, validation_alias="SHORTS_STAGE_TIMEOUT_SECONDS")
    shorts_disk_reservation_bytes: str | None = Field(default=None, validation_alias="SHORTS_DISK_RESERVATION_BYTES")
    longform_stage_timeout_seconds: str | None = Field(default=None, validation_alias="LONGFORM_STAGE_TIMEOUT_SECONDS")
    longform_disk_reservation_bytes: str | None = Field(default=None, validation_alias="LONGFORM_DISK_RESERVATION_BYTES")

    ffmpeg_exe: Path | None = Field(default=None, validation_alias="FFMPEG_EXE")
    ffprobe_exe: Path | None = Field(default=None, validation_alias="FFPROBE_EXE")

    # Secrets are modeled as SecretStr even though this milestone does not use
    # them. They are never serialized into logs or passed to child processes.
    telegram_bot_token: SecretStr | None = Field(default=None, validation_alias="TELEGRAM_BOT_TOKEN")
    youtube_client_secret: SecretStr | None = Field(default=None, validation_alias="YOUTUBE_CLIENT_SECRET")

    @field_validator(
        "min_free_space_bytes",
        "max_recovery_attempts",
        "worker_concurrency",
        "heavy_media_concurrency",
        mode="before",
    )
    @classmethod
    def positive_integer_limits(cls, value: Any) -> int:
        if isinstance(value, bool):
            raise ValueError("must be a positive finite integer")
        try:
            parsed = int(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("must be a positive finite integer") from exc
        if str(value).strip() != str(parsed) or parsed <= 0:
            raise ValueError("must be a positive finite integer")
        return parsed

    @classmethod
    def load(cls) -> "RuntimeSettings":
        """Load process environment over the selected DATA_ROOT secrets file."""
        return cls(_env_file=_env_files_for_data_root() or None)

    def profile_limits(self, name: str) -> "ProfileLimits":
        if name not in FORMAT_NAMES:
            raise ValueError(f"unknown format profile: {name}")
        timeout_raw = getattr(self, f"{name}_stage_timeout_seconds")
        disk_raw = getattr(self, f"{name}_disk_reservation_bytes")
        errors: list[str] = []
        timeout: Decimal | None = None
        disk_bytes: int | None = None
        try:
            if timeout_raw is None or not timeout_raw.strip():
                raise ValueError("missing stage timeout")
            timeout = Decimal(timeout_raw.strip())
            if not timeout.is_finite() or timeout <= 0:
                raise ValueError("stage timeout must be finite and positive")
        except (InvalidOperation, AttributeError, ValueError) as exc:
            errors.append(str(exc) or "invalid stage timeout")
        try:
            if disk_raw is None or not disk_raw.strip():
                raise ValueError("missing disk reservation")
            if not disk_raw.strip().isdigit():
                raise ValueError("disk reservation must be a positive finite integer")
            disk_bytes = int(disk_raw.strip())
            if disk_bytes <= 0:
                raise ValueError("disk reservation must be a positive finite integer")
        except (AttributeError, ValueError) as exc:
            errors.append(str(exc) or "invalid disk reservation")
        if errors:
            return ProfileLimits(name=name, enabled=False, reason="; ".join(errors))
        return ProfileLimits(name=name, enabled=True, timeout_seconds=timeout, disk_reservation_bytes=disk_bytes)

    def secret_values(self) -> tuple[str, ...]:
        values: list[str] = []
        for field in (self.telegram_bot_token, self.youtube_client_secret):
            if field is not None:
                value = field.get_secret_value()
                if len(value) >= 4:
                    values.append(value)
        return tuple(values)


@dataclass(frozen=True)
class ProfileLimits:
    name: str
    enabled: bool
    reason: str | None = None
    timeout_seconds: Decimal | None = None
    disk_reservation_bytes: int | None = None


def sanitized_validation_errors(error: ValidationError) -> list[dict[str, str]]:
    """Return field/message-only diagnostics; never include rejected inputs."""
    return [
        {"field": ".".join(str(part) for part in item.get("loc", ())), "message": str(item.get("msg", "invalid value"))}
        for item in error.errors(include_input=False)
    ]
