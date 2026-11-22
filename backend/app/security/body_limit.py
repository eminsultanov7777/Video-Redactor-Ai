"""A total request-body size limit enforced before any JSON parsing (M3.0-B audit condition).

``Content-Length`` alone is not enough: a chunked request has none, and a client can send more than it declares. This
pure ASGI middleware therefore:

1. refuses a request whose declared ``Content-Length`` is invalid, duplicated or larger than the limit (``413`` or
   ``400``) without reading the body;
2. otherwise reads the body from the ASGI ``receive`` channel, counting the bytes actually received, and refuses with
   ``413`` as soon as the count passes the limit, before the application sees any of it;
3. hands the application the complete, verified body as one message. Later ``receive`` calls go to the server, so
   disconnect notifications still arrive.

The application is never called for a refused request, so no route, validator or parser ever handles an oversized
body. Buffering is bounded by the limit itself.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

Scope = dict[str, Any]
Message = dict[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]


async def _reject(send: Send, status: int, detail: str) -> None:
    body = json.dumps({"detail": detail}).encode()
    await send({
        "type": "http.response.start",
        "status": status,
        "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                    (b"cache-control", b"no-store"), (b"connection", b"close")],
    })
    await send({"type": "http.response.body", "body": body})


class BodySizeLimitMiddleware:
    def __init__(self, app: Callable[..., Awaitable[None]], *, max_body_bytes: Callable[[], int] | int) -> None:
        self.app = app
        self._limit = max_body_bytes if callable(max_body_bytes) else (lambda: max_body_bytes)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = int(self._limit())
        declared = [value for name, value in scope.get("headers", []) if name.lower() == b"content-length"]
        if len(declared) > 1:
            await _reject(send, 400, "duplicate content-length header")
            return
        if declared:
            text = declared[0].decode("latin-1").strip()
            if not text.isdigit():
                await _reject(send, 400, "invalid content-length header")
                return
            if int(text) > limit:
                await _reject(send, 413, f"request body exceeds the {limit}-byte limit")
                return

        chunks: list[bytes] = []
        received = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return  # the client went away; there is nobody to answer
            if message["type"] != "http.request":  # pragma: no cover - not produced by ASGI servers
                continue
            chunk = message.get("body", b"")
            received += len(chunk)
            if received > limit:
                await _reject(send, 413, f"request body exceeds the {limit}-byte limit")
                return
            chunks.append(chunk)
            if not message.get("more_body", False):
                break

        body = b"".join(chunks)
        delivered = False

        async def replay() -> Message:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


__all__ = ["BodySizeLimitMiddleware"]
