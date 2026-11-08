from __future__ import annotations

from typing import TYPE_CHECKING

import httpx

from src.app.domain.workspaces.notifications import is_public_address
from src.app.infrastructure.ai.addresses import (
    BlockedAddressError,
    Resolver,
    pinned_address,
    system_resolver,
)

if TYPE_CHECKING:
    from collections.abc import Callable


class PinnedTransport(httpx.AsyncHTTPTransport):
    def __init__(
        self,
        *,
        allow_private: bool,
        resolver: Resolver = system_resolver,
        is_public: Callable[[str], bool] = is_public_address,
    ) -> None:
        super().__init__(trust_env=False)
        self._allow_private = allow_private
        self._resolver = resolver
        self._is_public = is_public

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        port = request.url.port or (443 if request.url.scheme == "https" else 80)
        try:
            address = await pinned_address(
                self._resolver,
                host,
                port,
                allow_private=self._allow_private,
                is_public=self._is_public,
            )
        except OSError as failure:
            raise httpx.ConnectError("unresolvable host", request=request) from failure
        except BlockedAddressError as blocked:
            raise httpx.ConnectError("blocked address", request=request) from blocked
        request.url = request.url.copy_with(host=address)
        request.extensions = {**request.extensions, "sni_hostname": host}
        return await super().handle_async_request(request)
