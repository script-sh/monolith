"""The address a per-IP limit is keyed on. An IPv6 client owns a whole /64, so keying on the full
address would hand one host 2^64 buckets; IPv4 stays exact."""

from __future__ import annotations

from ipaddress import IPv6Address, ip_address, ip_network


def throttle_address(client_ip: str) -> str:
    try:
        address = ip_address(client_ip)
    except ValueError:
        return client_ip
    if isinstance(address, IPv6Address):
        mapped = address.ipv4_mapped
        if mapped is not None:
            return str(mapped)
        return str(ip_network(f"{address}/64", strict=False))
    return str(address)
