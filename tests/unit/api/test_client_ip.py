from __future__ import annotations

import pytest
from starlette.datastructures import Headers
from starlette.requests import Request

from src.app.presentation.api.client_ip import resolve_client_ip


def request_with(peer: str | None, forwarded: str | None = None) -> Request:
    headers = Headers({"x-forwarded-for": forwarded} if forwarded is not None else {})
    scope = {
        "type": "http",
        "headers": headers.raw,
        "client": (peer, 12345) if peer is not None else None,
    }
    return Request(scope)


def test_no_proxy_reads_the_socket_peer() -> None:
    assert resolve_client_ip(request_with("203.0.113.7"), 0) == "203.0.113.7"


def test_no_proxy_ignores_a_forwarded_header_entirely() -> None:
    """With no proxy in front the header is client-controlled, so it must not be read."""
    request = request_with("203.0.113.7", forwarded="10.9.9.9")

    assert resolve_client_ip(request, 0) == "203.0.113.7"


def test_one_trusted_hop_takes_the_rightmost_entry() -> None:
    request = request_with("172.18.0.2", forwarded="198.51.100.5")

    assert resolve_client_ip(request, 1) == "198.51.100.5"


def test_two_trusted_hops_take_the_second_entry_from_the_right() -> None:
    """The leftmost entry is the spoofable one: a client can prepend anything."""
    request = request_with("172.18.0.2", forwarded="1.2.3.4, 198.51.100.5, 172.18.0.9")

    assert resolve_client_ip(request, 2) == "198.51.100.5"


def test_a_chain_shorter_than_the_hop_count_refuses_to_guess() -> None:
    request = request_with("172.18.0.2", forwarded="198.51.100.5")

    assert resolve_client_ip(request, 3) is None


def test_a_missing_forwarded_header_behind_a_proxy_is_unresolvable() -> None:
    """Configuration says a proxy adds the header; its absence means the two disagree."""
    assert resolve_client_ip(request_with("172.18.0.2"), 1) is None


@pytest.mark.parametrize("garbage", ["not-an-ip", "", "999.999.999.999", "::gg"])
def test_an_unparseable_address_is_rejected(garbage: str) -> None:
    request = request_with("172.18.0.2", forwarded=f"{garbage}, 172.18.0.9")

    assert resolve_client_ip(request, 2) is None


def test_ipv6_is_normalised() -> None:
    request = request_with("172.18.0.2", forwarded="2001:0DB8:0000:0000:0000:0000:0000:0001")

    assert resolve_client_ip(request, 1) == "2001:db8::1"


def test_a_missing_client_without_a_proxy_is_unresolvable() -> None:
    assert resolve_client_ip(request_with(None), 0) is None
