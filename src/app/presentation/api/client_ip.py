from __future__ import annotations

from ipaddress import ip_address
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from starlette.requests import Request


def _valid(candidate: str) -> str | None:
    try:
        return str(ip_address(candidate))
    except ValueError:
        return None


def _peer(request: Request) -> str | None:
    return _valid(request.client.host) if request.client else None


def resolve_client_ip(request: Request, trusted_proxy_hops: int) -> str | None:
    """Each trusted proxy appends the address it received from, so the client sits
    `trusted_proxy_hops` entries from the right. None means the address could not be
    established and callers must fail closed rather than substitute a default."""
    if trusted_proxy_hops <= 0:
        return _peer(request)

    forwarded = request.headers.get("x-forwarded-for")
    if not forwarded:
        return None

    chain = [part.strip() for part in forwarded.split(",") if part.strip()]
    if len(chain) < trusted_proxy_hops:
        return None
    return _valid(chain[-trusted_proxy_hops])
