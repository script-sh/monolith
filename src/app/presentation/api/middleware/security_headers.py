from __future__ import annotations

from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Message, Receive, Scope, Send

_API_CSP: Final = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
_DOCS_CSP: Final = (
    "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
    "script-src 'self' 'unsafe-inline'; connect-src 'self'; "
    "frame-ancestors 'none'; base-uri 'none'"
)
_HSTS: Final = b"max-age=31536000; includeSubDomains"
_API_PREFIX: Final = "/api/"


def _forwarded_proto_is_https(scope: Scope) -> bool:
    headers: list[tuple[bytes, bytes]] = scope.get("headers", [])
    for name, value in headers:
        if name == b"x-forwarded-proto":
            return value.split(b",")[0].strip().lower() == b"https"
    return False


class SecurityHeadersMiddleware:
    def __init__(
        self, app: ASGIApp, *, docs_enabled: bool, hsts_enabled: bool, behind_proxy: bool
    ) -> None:
        self._app = app
        self._headers: dict[bytes, bytes] = {
            b"x-content-type-options": b"nosniff",
            b"x-frame-options": b"DENY",
            b"referrer-policy": b"no-referrer",
            b"permissions-policy": b"geolocation=(), microphone=(), camera=()",
            b"cross-origin-opener-policy": b"same-origin",
            b"content-security-policy": (_DOCS_CSP if docs_enabled else _API_CSP).encode(),
        }
        self._hsts_enabled = hsts_enabled
        self._behind_proxy = behind_proxy

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        headers = dict(self._headers)
        if scope.get("path", "").startswith(_API_PREFIX):
            headers[b"cache-control"] = b"no-store"
        if self._hsts_enabled and self._is_https(scope):
            headers[b"strict-transport-security"] = _HSTS

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                already_set = {name.lower() for name, _ in message["headers"]}
                message["headers"].extend(
                    (name, value) for name, value in headers.items() if name not in already_set
                )
            await send(message)

        await self._app(scope, receive, send_with_headers)

    def _is_https(self, scope: Scope) -> bool:
        if scope.get("scheme") == "https":
            return True
        return self._behind_proxy and _forwarded_proto_is_https(scope)
