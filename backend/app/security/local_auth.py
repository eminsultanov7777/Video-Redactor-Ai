"""Local request authentication for a loopback-only API.

Any web page the user visits can send requests to ``127.0.0.1``. Three checks
stop that from reaching the API:

* **Host** must be a loopback name with the API port (blocks DNS rebinding).
* **Origin**, when present, must be the API's own origin or an allowed dev
  origin (blocks cross-site form posts and fetches).
* **Content-Type** of every write request (POST, PUT, PATCH, DELETE) under
  ``/api`` must be ``application/json``, which a plain HTML form cannot send.
* **X-Studio-Token** must match the per-install token. It is a custom header,
  so a foreign origin cannot send it without a CORS preflight, which fails
  because the API sends no CORS headers.

The SPA obtains the token from ``GET /api/v1/session``, which answers only
requests the browser marks ``Sec-Fetch-Site: same-origin``. A cross-site page
cannot read that response either, because there are no CORS headers.
"""

from __future__ import annotations

import hmac
import json
import secrets
from collections.abc import Awaitable, Callable, Iterable
from pathlib import Path
from typing import Any

from app.runtime.atomic import atomic_write_text

TOKEN_HEADER = "x-studio-token"
SESSION_PATH = "/api/v1/session"
TOKEN_FILE_NAME = "session.token"
WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

Scope = dict[str, Any]
Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]


def load_or_create_token(run_dir: Path) -> str:
    """Return the per-install token, creating it on first start."""
    path = run_dir / TOKEN_FILE_NAME
    try:
        value = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        value = ""
    if len(value) < 32:
        value = secrets.token_urlsafe(32)
        atomic_write_text(path, value + "\n")
    return value


class LocalAccessMiddleware:
    """Pure ASGI middleware enforcing the Host, Origin, token and session rules above."""

    def __init__(
        self, app: Callable[..., Awaitable[None]], *, port: int, token: Callable[[], str],
        extra_origins: Iterable[str] = (),
    ) -> None:
        self.app = app
        self.allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        self.allowed_origins = {f"http://{host}" for host in self.allowed_hosts} | set(extra_origins)
        self._token = token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        headers: dict[str, str] = {}
        for raw_name, raw_value in scope.get("headers", []):
            name = raw_name.decode("latin-1").lower()
            if name in headers:  # duplicated security headers are refused outright
                if name in ("host", "origin", TOKEN_HEADER, "sec-fetch-site", "content-type"):
                    await _reject(send, 400, "duplicate header")
                    return
                continue
            headers[name] = raw_value.decode("latin-1")

        if headers.get("host", "").lower() not in self.allowed_hosts:
            await _reject(send, 403, "host not allowed")
            return
        origin = headers.get("origin")
        if origin is not None and origin not in self.allowed_origins:
            await _reject(send, 403, "origin not allowed")
            return

        path: str = scope.get("path", "")
        if path == SESSION_PATH:
            if scope.get("method") != "GET" or headers.get("sec-fetch-site") != "same-origin":
                await _reject(send, 403, "session bootstrap is only available to the studio page")
                return
        elif path == "/api" or path.startswith("/api/"):
            supplied = headers.get(TOKEN_HEADER, "")
            if not supplied or not hmac.compare_digest(supplied.encode(), self._token().encode()):
                await _reject(send, 401, "missing or invalid studio token")
                return
            if scope.get("method") in WRITE_METHODS:
                media_type = headers.get("content-type", "").split(";")[0].strip().lower()
                if media_type != "application/json":
                    await _reject(send, 415, "write requests must be application/json")
                    return
        await self.app(scope, receive, send)


async def _reject(send: Send, status: int, detail: str) -> None:
    body = json.dumps({"detail": detail}).encode()
    await send({
        "type": "http.response.start",
        "status": status,
        "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                    (b"cache-control", b"no-store")],
    })
    await send({"type": "http.response.body", "body": body})
