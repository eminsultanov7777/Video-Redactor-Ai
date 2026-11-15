from __future__ import annotations

import pytest

from src.config.settings import RuntimeSettings


@pytest.fixture
def settings_factory(tmp_path):
    def build(**overrides):
        values = {
            "DATA_ROOT": str(tmp_path / "data"),
            "MIN_FREE_SPACE_BYTES": "1",
            "MAX_RECOVERY_ATTEMPTS": "2",
            "WORKER_CONCURRENCY": "2",
            "HEAVY_MEDIA_CONCURRENCY": "1",
            "SHORTS_STAGE_TIMEOUT_SECONDS": "30",
            "SHORTS_DISK_RESERVATION_BYTES": "1048576",
            "LONGFORM_STAGE_TIMEOUT_SECONDS": "120",
            "LONGFORM_DISK_RESERVATION_BYTES": "4194304",
        }
        values.update({key: (str(value) if value is not None else None) for key, value in overrides.items()})
        return RuntimeSettings(_env_file=None, **values)

    return build
