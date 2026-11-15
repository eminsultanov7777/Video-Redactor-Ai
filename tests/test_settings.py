from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from src.config.settings import RuntimeSettings


def test_valid_global_and_profile_configuration(settings_factory):
    settings = settings_factory()
    assert settings.worker_concurrency == 2
    assert settings.heavy_media_concurrency == 1
    assert settings.profile_limits("shorts").enabled
    assert settings.profile_limits("shorts").timeout_seconds == Decimal("30")
    assert settings.profile_limits("longform").disk_reservation_bytes == 4194304


@pytest.mark.parametrize(
    "field,value",
    [
        ("MIN_FREE_SPACE_BYTES", ""),
        ("MIN_FREE_SPACE_BYTES", "0"),
        ("MAX_RECOVERY_ATTEMPTS", "-1"),
        ("WORKER_CONCURRENCY", "NaN"),
        ("HEAVY_MEDIA_CONCURRENCY", "Infinity"),
        ("WORKER_CONCURRENCY", "1.5"),
    ],
)
def test_invalid_global_limits_fail_closed(settings_factory, field, value):
    with pytest.raises(ValidationError):
        settings_factory(**{field: value})


def test_missing_mandatory_global_setting_fails(settings_factory):
    base = settings_factory()
    data = base.model_dump(by_alias=False)
    data.pop("worker_concurrency")
    with pytest.raises(ValidationError):
        RuntimeSettings(_env_file=None, **data)


@pytest.mark.parametrize(
    "field,value",
    [
        ("SHORTS_STAGE_TIMEOUT_SECONDS", None),
        ("SHORTS_STAGE_TIMEOUT_SECONDS", "0"),
        ("SHORTS_STAGE_TIMEOUT_SECONDS", "Infinity"),
        ("SHORTS_DISK_RESERVATION_BYTES", "NaN"),
        ("SHORTS_DISK_RESERVATION_BYTES", "-2"),
        ("SHORTS_DISK_RESERVATION_BYTES", None),
    ],
)
def test_invalid_format_settings_disable_only_that_format(settings_factory, field, value):
    settings = settings_factory(**{field: value})
    assert not settings.profile_limits("shorts").enabled
    assert settings.profile_limits("shorts").reason
    assert settings.profile_limits("longform").enabled


@pytest.mark.parametrize(
    "field",
    ["LONGFORM_STAGE_TIMEOUT_SECONDS", "LONGFORM_DISK_RESERVATION_BYTES"],
)
def test_missing_longform_values_are_actual_none_and_disable_longform(settings_factory, field):
    settings = settings_factory(**{field: None})
    assert getattr(settings, field.lower()) is None
    assert not settings.profile_limits("longform").enabled
    assert settings.profile_limits("shorts").enabled


def test_secret_settings_are_secret_str_and_not_exported(settings_factory):
    settings = settings_factory(TELEGRAM_BOT_TOKEN="123456:secret-value")
    assert settings.telegram_bot_token.get_secret_value() == "123456:secret-value"
    assert "secret-value" not in repr(settings.telegram_bot_token)
