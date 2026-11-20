from __future__ import annotations

import httpx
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


@pytest.fixture(autouse=True)
def no_real_network(monkeypatch):
    """Tests never reach a real network service (no provider calls, paid or otherwise).

    httpx's real transports are replaced for every test; in-memory transports
    (``httpx.MockTransport``, Starlette's TestClient transport) are unaffected.
    """

    def refuse(*_args, **_kwargs):
        raise AssertionError("a test attempted a real network request")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", refuse)
