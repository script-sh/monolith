from __future__ import annotations

import json
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Mapping

    from starlette.types import ASGIApp, Message, Receive, Scope, Send

_BODY: Final = json.dumps(
    {"error": {"code": "payload_too_large", "message": "Request body is too large."}}
).encode()
_HEADERS: Final = [
    (b"content-type", b"application/json"),
    (b"content-length", str(len(_BODY)).encode()),
]


def _declared_length(scope: Scope) -> int | None:
    headers: list[tuple[bytes, bytes]] = scope.get("headers", [])
    for name, value in headers:
        if name == b"content-length":
            try:
                return int(value)
            except ValueError:
                return None
    return None


async def _reject(send: Send) -> None:
    await send({"type": "http.response.start", "status": 413, "headers": list(_HEADERS)})
    await send({"type": "http.response.body", "body": _BODY})


class BodySizeLimitMiddleware:
    """Answers 413 itself rather than raising, since an exception here would reach
    ServerErrorMiddleware above and become a 500 that has already begun sending."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        max_bytes: int,
        overrides: Mapping[str, int] | None = None,
        prefix_caps: Mapping[str, int] | None = None,
    ) -> None:
        """`overrides` replace the limit for one exact path; `prefix_caps` only ever tighten it
        for every path under a prefix."""
        self._app = app
        self._max_bytes = max_bytes
        self._overrides = overrides or {}
        self._prefix_caps = prefix_caps or {}

    def _limit_for(self, path: str) -> int:
        if path in self._overrides:
            return self._overrides[path]
        caps = [cap for prefix, cap in self._prefix_caps.items() if path.startswith(prefix)]
        return min([self._max_bytes, *caps])

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        limit = self._limit_for(scope["path"])
        declared = _declared_length(scope)
        if declared is not None and declared > limit:
            await _reject(send)
            return

        received = 0
        rejected = False

        async def counting_receive() -> Message:
            nonlocal received, rejected
            if rejected:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    rejected = True
                    await _reject(send)
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message: Message) -> None:
            if not rejected:
                await send(message)

        await self._app(scope, counting_receive, guarded_send)
