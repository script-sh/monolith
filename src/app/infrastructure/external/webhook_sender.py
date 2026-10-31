"""Webhook delivery over httpx, refusing any address that is not public
(`NOTIFICATIONS_SPEC.md` N5, N7)."""

from __future__ import annotations

import asyncio
import socket
from typing import TYPE_CHECKING, Final
from urllib.parse import urlsplit, urlunsplit

import httpx

from src.app.application.common.ports.webhook_sender import WebhookResult, WebhookSender
from src.app.domain.workspaces.notifications import is_public_address

if TYPE_CHECKING:
    from collections.abc import Mapping

TIMEOUT_SECONDS: Final = 5.0


class HttpxWebhookSender(WebhookSender):
    """The host is resolved here and the request goes to the address that was checked, with the
    name kept for the Host header and for TLS. Letting httpx resolve it again would let a name
    that answered with a public address the first time answer with 127.0.0.1 the second."""

    def __init__(self, *, allow_private: bool = False) -> None:
        self._allow_private = allow_private

    async def post(self, url: str, body: bytes, headers: Mapping[str, str]) -> WebhookResult:
        parts = urlsplit(url)
        host = parts.hostname
        if parts.scheme != "https" and not self._allow_private:
            return WebhookResult(None, "not_https")
        if host is None:
            return WebhookResult(None, "invalid_url")
        try:
            address = await self._resolve(
                host, parts.port or (443 if parts.scheme == "https" else 80)
            )
        except OSError:
            return WebhookResult(None, "unresolvable_host")
        if address is None:
            return WebhookResult(None, "blocked_address")

        netloc = f"[{address}]" if ":" in address else address
        if parts.port is not None:
            netloc = f"{netloc}:{parts.port}"
        pinned = urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, follow_redirects=False) as client:
                response = await client.post(
                    pinned,
                    content=body,
                    headers={**headers, "Host": parts.netloc.rsplit("@", 1)[-1]},
                    extensions={"sni_hostname": host},
                )
        except httpx.HTTPError as exc:
            return WebhookResult(None, type(exc).__name__)
        return WebhookResult(response.status_code)

    async def _resolve(self, host: str, port: int) -> str | None:
        """The first address, or None when any address the name has is not public: a name with
        one private record among public ones is refused rather than raced."""
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
        addresses = [str(info[4][0]) for info in infos]
        if not addresses:
            return None
        if not self._allow_private and not all(is_public_address(a) for a in addresses):
            return None
        return addresses[0]
