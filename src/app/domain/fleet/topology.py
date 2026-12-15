"""The service map (`MACHINE_INSIGHT_PLAN` 13): who talks to whom, built from what each machine
reported about its own sockets (the `connections` inspection).

A machine knows its peers only by address. An address is matched to a machine when exactly one
machine claims it; one claimed by two (hosts sharing a network namespace, a floating address) names
nobody rather than somebody wrong. Whatever matches no machine is drawn as the internet, per port,
or as an unknown internal network, per /24 (/64 for IPv6).
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    import uuid

MAX_EDGES: Final = 400
INTERNET: Final = "internet"
INTERNAL: Final = "internal"
MACHINE: Final = "machine"


@dataclass(frozen=True, slots=True)
class PeerCount:
    peer: str
    port: int
    count: int


@dataclass(frozen=True, slots=True)
class Observation:
    machine_id: uuid.UUID
    addresses: tuple[str, ...]
    outgoing: tuple[PeerCount, ...]
    incoming: tuple[PeerCount, ...]


@dataclass(frozen=True, slots=True)
class Node:
    id: str
    kind: str
    label: str
    machine_id: uuid.UUID | None


@dataclass(frozen=True, slots=True)
class Edge:
    source: str
    target: str
    port: int
    count: int


@dataclass(frozen=True, slots=True)
class Topology:
    nodes: list[Node]
    edges: list[Edge]


def owners(observations: list[Observation]) -> dict[str, uuid.UUID]:
    claimed: dict[str, set[uuid.UUID]] = {}
    for item in observations:
        for address in item.addresses:
            claimed.setdefault(address, set()).add(item.machine_id)
    return {
        address: next(iter(machines)) for address, machines in claimed.items() if len(machines) == 1
    }


def _outside(peer: str, port: int) -> Node:
    try:
        address = ipaddress.ip_address(peer)
    except ValueError:
        return Node(f"{INTERNET}:{port}", INTERNET, f"internet :{port}", None)
    if not address.is_private:
        return Node(f"{INTERNET}:{port}", INTERNET, f"internet :{port}", None)
    prefix = 64 if address.version == 6 else 24
    network = ipaddress.ip_network(f"{address}/{prefix}", strict=False)
    return Node(f"{INTERNAL}:{network}", INTERNAL, str(network), None)


def build(machines: list[tuple[uuid.UUID, str]], observations: list[Observation]) -> Topology:
    known = {machine_id for machine_id, _ in machines}
    by_address = {address: who for address, who in owners(observations).items() if who in known}
    nodes: dict[str, Node] = {
        str(machine_id): Node(str(machine_id), MACHINE, name, machine_id)
        for machine_id, name in machines
    }
    counts: dict[tuple[str, str, int], int] = {}

    def link(source: Node, target: Node, port: int, count: int) -> None:
        if source.id == target.id:
            return
        nodes.setdefault(source.id, source)
        nodes.setdefault(target.id, target)
        key = (source.id, target.id, port)
        counts[key] = max(counts.get(key, 0), count)

    for item in observations:
        if item.machine_id not in known:
            continue
        me = nodes[str(item.machine_id)]
        for sent in item.outgoing:
            owner = by_address.get(sent.peer)
            peer = nodes[str(owner)] if owner is not None else _outside(sent.peer, sent.port)
            link(me, peer, sent.port, sent.count)
        for received in item.incoming:
            owner = by_address.get(received.peer)
            peer = (
                nodes[str(owner)] if owner is not None else _outside(received.peer, received.port)
            )
            link(peer, me, received.port, received.count)

    ranked = sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))[:MAX_EDGES]
    edges = [Edge(source, target, port, count) for (source, target, port), count in ranked]
    used = {edge.source for edge in edges} | {edge.target for edge in edges}
    kept = [node for node in nodes.values() if node.kind == MACHINE or node.id in used]
    return Topology(sorted(kept, key=lambda node: (node.kind, node.label)), edges)
