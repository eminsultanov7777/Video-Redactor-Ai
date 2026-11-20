from __future__ import annotations

import pytest

from app.config import Settings
from app.storage.paths import DataLayout


@pytest.fixture
def settings(tmp_path, monkeypatch) -> Settings:
    root = tmp_path / "data"
    monkeypatch.setenv("STUDIO_DATA_ROOT", str(root))
    return Settings()


@pytest.fixture
def layout(settings) -> DataLayout:
    value = DataLayout(settings.data_root)
    value.ensure()
    return value
