from __future__ import annotations

import uuid

from src.app.domain.fleet.topology import Observation, PeerCount, build

WEB = uuid.uuid4()
DB = uuid.uuid4()
CACHE = uuid.uuid4()
LONELY = uuid.uuid4()
MACHINES = [(WEB, "web-1"), (DB, "db-1"), (CACHE, "cache-1"), (LONELY, "lonely")]


def seen(
    machine: uuid.UUID,
    *addresses: str,
    out: tuple[PeerCount, ...] = (),
    into: tuple[PeerCount, ...] = (),
) -> Observation:
    return Observation(machine, addresses, out, into)


def test_both_ends_of_one_connection_are_one_edge_with_the_larger_count() -> None:
    graph = build(
        MACHINES,
        [
            seen(WEB, "10.0.0.5", out=(PeerCount("10.0.0.9", 5432, 3),)),
            seen(DB, "10.0.0.9", into=(PeerCount("10.0.0.5", 5432, 4),)),
        ],
    )

    assert [(e.source, e.target, e.port, e.count) for e in graph.edges] == [
        (str(WEB), str(DB), 5432, 4)
    ]


def test_an_address_two_machines_claim_names_nobody() -> None:
    graph = build(
        MACHINES,
        [
            seen(WEB, "10.0.0.5", out=(PeerCount("10.0.0.9", 5432, 3),)),
            seen(DB, "10.0.0.9"),
            seen(CACHE, "10.0.0.9"),
        ],
    )

    targets = {edge.target for edge in graph.edges}
    assert str(DB) not in targets and str(CACHE) not in targets
    assert targets == {"internal:10.0.0.0/24"}


def test_a_stranger_is_the_internet_per_port_and_an_unknown_host_a_network_per_subnet() -> None:
    graph = build(
        MACHINES,
        [
            seen(
                WEB,
                "10.0.0.5",
                out=(PeerCount("93.184.216.34", 443, 9), PeerCount("172.16.4.2", 6379, 1)),
                into=(
                    PeerCount("1.1.1.1", 443, 20),
                    PeerCount("1.0.0.1", 443, 5),
                    PeerCount("172.16.4.77", 6379, 2),
                ),
            ),
        ],
    )

    nodes = {node.id: node.kind for node in graph.nodes}
    assert nodes["internet:443"] == "internet"
    assert nodes["internal:172.16.4.0/24"] == "internal"
    inbound = [e for e in graph.edges if e.target == str(WEB) and e.source == "internet:443"]
    assert [e.count for e in inbound] == [20]
    assert str(LONELY) in nodes


def test_a_machine_without_an_answer_stays_on_the_map_and_a_stranger_node_never_stands_alone() -> (
    None
):
    graph = build(MACHINES, [seen(WEB, "10.0.0.5")])

    assert {node.id for node in graph.nodes} == {str(m) for m, _ in MACHINES}
    assert graph.edges == []


def test_a_machine_that_talks_to_itself_draws_no_loop() -> None:
    graph = build(
        MACHINES,
        [seen(WEB, "10.0.0.5", out=(PeerCount("10.0.0.5", 8080, 2),))],
    )

    assert graph.edges == []
