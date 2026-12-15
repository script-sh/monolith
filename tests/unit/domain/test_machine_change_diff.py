from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from src.app.domain.fleet.changes import (
    BULK_ABOVE,
    Attribution,
    Change,
    JobWindow,
    attribute,
    diff,
)
from src.app.domain.fleet.inventory import parse_inventory

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


def document(sections: dict[str, Any]) -> Any:
    import json

    return parse_inventory(
        json.dumps(
            {"schema": 1, "scanned_at": "2026-12-15T10:00:00Z", "sections": sections}
        ).encode()
    )


def packages(**versions: str) -> dict[str, Any]:
    return {
        "packages": {
            "packages": {name: {"version": version} for name, version in versions.items()},
            "upgradable": [],
        }
    }


def kinds(changes: list[Change]) -> list[tuple[str, str]]:
    return [(c.kind, c.subject) for c in changes]


def test_the_first_snapshot_and_two_equal_ones_produce_nothing() -> None:
    same = document(packages(curl="1"))

    assert diff(None, same) == []
    assert diff(same, document(packages(curl="1"))) == []


def test_a_section_new_to_the_agent_is_a_baseline_not_a_wave_of_installs() -> None:
    changes = diff(
        document({"kernels": {"running": "6.1", "installed": ["6.1"]}}),
        document({**packages(curl="1", vim="2"), "kernels": {"running": "6.1", "installed": []}}),
    )

    assert kinds(changes) == [("inventory_extended", "packages")]


def test_installed_removed_upgraded_and_a_new_kernel_are_each_one_change() -> None:
    changes = diff(
        document({**packages(curl="1", vim="2"), "kernels": {"running": "6.1", "installed": []}}),
        document({**packages(curl="2", git="3"), "kernels": {"running": "6.2", "installed": []}}),
    )

    assert kinds(changes) == [
        ("kernel_changed", "6.2"),
        ("package_installed", "git"),
        ("package_removed", "vim"),
        ("package_upgraded", "curl"),
    ]


def test_five_thousand_installs_become_one_bulk_event_with_a_count_and_the_first_names() -> None:
    many = {f"p{i:05d}": "1" for i in range(5000)}

    changes = diff(document(packages(base="1")), document(packages(base="1", **many)))

    assert len(changes) == 1
    assert changes[0].kind == "bulk"
    assert changes[0].after is not None
    assert changes[0].after["count"] == 5000
    assert len(changes[0].after["subjects"]) == 20
    assert BULK_ABOVE < 5000


def window(finished_minutes_ago: int | None, packages: set[str]) -> JobWindow:
    started = NOW - timedelta(minutes=(finished_minutes_ago or 0) + 10)
    finished = (
        None if finished_minutes_ago is None else NOW - timedelta(minutes=finished_minutes_ago)
    )
    return JobWindow(uuid4(), uuid4(), started, finished, 7, frozenset(packages))


def test_named_package_is_managed_pulled_in_is_indirect_manual_is_not() -> None:
    named = Change("package_upgraded", "curl")
    pulled = Change("package_installed", "libcurl")
    job = window(5, {"curl"})

    managed, indirect = attribute([named, pulled], NOW, NOW - timedelta(hours=1), [job])
    manual = attribute([named], NOW, NOW - timedelta(hours=1), [])[0]
    old = attribute([pulled], NOW, NOW - timedelta(hours=3), [window(120, {"curl"})])[0]

    assert managed.attribution is Attribution.MANAGED
    assert managed.job_id == job.job_id
    assert managed.approved_by == 7
    assert indirect.attribution is Attribution.MANAGED_INDIRECT
    assert manual.attribution is Attribution.UNMANAGED
    assert old.attribution is Attribution.UNMANAGED


def test_a_job_that_ended_before_the_previous_scan_manages_nothing() -> None:
    long_ago = window(600, {"curl"})

    found = attribute(
        [Change("package_upgraded", "curl")], NOW, NOW - timedelta(hours=2), [long_ago]
    )

    assert found[0].attribution is Attribution.UNMANAGED
