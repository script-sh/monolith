from __future__ import annotations

import asyncio
import socket
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

from src.app.application.common.ports.outbound_addresses import AddressCheck, OutboundAddresses
from src.app.domain.workspaces.notifications import is_public_address

type Resolver = Callable[[str, int], Awaitable[list[str]]]


class BlockedAddressError(Exception):
    pass


async def system_resolver(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


async def pinned_address(
    resolver: Resolver,
    host: str,
    port: int,
    *,
    allow_private: bool,
    is_public: Callable[[str], bool] = is_public_address,
) -> str:
    addresses = await resolver(host, port)
    if not addresses:
        raise BlockedAddressError
    if not allow_private and not all(is_public(address) for address in addresses):
        raise BlockedAddressError
    return addresses[0]


class ResolvingAddresses(OutboundAddresses):
    def __init__(
        self,
        *,
        allow_private: bool,
        resolver: Resolver = system_resolver,
        is_public: Callable[[str], bool] = is_public_address,
    ) -> None:
        self._allow_private = allow_private
        self._resolver = resolver
        self._is_public = is_public

    async def check(self, url: str) -> AddressCheck:
        parts = urlsplit(url)
        if parts.scheme != "https" and not (self._allow_private and parts.scheme == "http"):
            return AddressCheck.NOT_HTTPS
        if parts.hostname is None:
            return AddressCheck.INVALID_URL
        try:
            await pinned_address(
                self._resolver,
                parts.hostname,
                parts.port or (443 if parts.scheme == "https" else 80),
                allow_private=self._allow_private,
                is_public=self._is_public,
            )
        except OSError:
            return AddressCheck.UNRESOLVABLE_HOST
        except BlockedAddressError:
            return AddressCheck.BLOCKED_ADDRESS
        return AddressCheck.OK
