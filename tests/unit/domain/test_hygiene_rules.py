from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from src.app.domain.fleet.hygiene import HygieneInputs, Listening, Rule, recommend
from src.app.domain.fleet.inventory import parse_inventory

if TYPE_CHECKING:
    from collections.abc import Mapping

NOW = datetime(2026, 12, 14, tzinfo=UTC)


def inputs(
    sections: Mapping[str, object],
    *,
    listening: tuple[Listening, ...] = (),
    managed: frozenset[str] = frozenset(),
) -> HygieneInputs:
    document = parse_inventory(
        json.dumps(
            {"schema": 1, "scanned_at": NOW.isoformat(), "duration_ms": 1, "sections": sections}
        ).encode()
    )
    return HygieneInputs(document, NOW, listening, managed)


def package(**detail: object) -> dict[str, object]:
    return {"version": "1", "size_kb": 2048, **detail}


def found(result: HygieneInputs) -> dict[tuple[str, str], object]:
    return {(item.rule, item.subject): item for item in recommend(result)}


def test_a_guarded_or_playbook_managed_package_is_never_offered_for_removal() -> None:
    sections = {
        "packages": {
            "autoremovable": ["libc6", "sudo", "mine", "spare"],
            "packages": {
                "libc6": package(priority="required"),
                "sudo": package(),
                "mine": package(),
                "spare": package(),
            },
        }
    }

    rules = found(inputs(sections, managed=frozenset({"mine"})))

    assert list(rules) == [(Rule.AUTOREMOVE, "spare")]


def test_old_kernels_keep_the_running_one_and_the_numerically_newest() -> None:
    sections = {
        "kernels": {
            "running": "6.8.0-9-generic",
            "installed": ["6.8.0-9-generic", "6.8.0-45-generic", "6.8.0-31-generic"],
        },
        "packages": {
            "packages": {
                "linux-image-6.8.0-9-generic": package(),
                "linux-image-6.8.0-45-generic": package(),
                "linux-image-6.8.0-31-generic": package(),
            }
        },
    }

    assert list(found(inputs(sections))) == [(Rule.OLD_KERNEL, "linux-image-6.8.0-31-generic")]


def test_an_unused_program_needs_tracked_access_times_old_enough_and_not_running() -> None:
    old = (NOW - timedelta(days=200)).isoformat()
    recent = (NOW - timedelta(days=10)).isoformat()

    def sections(tracked: bool) -> dict[str, object]:
        return {
            "packages": {
                "manual": ["telnet", "fresh", "serving"],
                "packages": {"telnet": package(), "fresh": package(), "serving": package()},
            },
            "last_used": {
                "atime_tracked": tracked,
                "items": {
                    "telnet": {"atime": old, "files": 1},
                    "fresh": {"atime": recent, "files": 1},
                    "serving": {"atime": old, "files": 1, "running": True},
                },
            },
        }

    assert list(found(inputs(sections(True)))) == [(Rule.UNUSED_PROGRAM, "telnet")]
    assert found(inputs(sections(False))) == {}


def test_a_large_unused_program_is_its_own_rule_and_reports_what_it_would_free() -> None:
    old = (NOW - timedelta(days=400)).isoformat()
    sections = {
        "packages": {"packages": {"bigtool": package(size_kb=300 * 1024)}},
        "last_used": {"atime_tracked": True, "items": {"bigtool": {"atime": old, "files": 2}}},
    }

    item = found(inputs(sections))[(Rule.LARGE_UNUSED, "bigtool")]

    assert item.saves_mb == 300  # type: ignore[attr-defined]


def test_evidence_key_changes_only_when_the_evidence_does() -> None:
    def key(candidate: str) -> str:
        sections = {
            "packages": {"upgradable": [{"name": "curl", "current": "1", "candidate": candidate}]}
        }
        return recommend(inputs(sections))[0].evidence_key

    assert key("2") == key("2")
    assert key("2") != key("3")


def test_a_database_port_open_to_the_world_is_reported_once_and_a_closed_one_is_not() -> None:
    sockets = (
        Listening("tcp", 5432, True, "postgres"),
        Listening("tcp6", 5432, True, "postgres"),
        Listening("tcp", 6379, False, "redis"),
        Listening("tcp", 8080, True, "app"),
    )

    assert list(found(inputs({}, listening=sockets))) == [(Rule.PUBLIC_DATABASE_PORT, "tcp/5432")]


def test_an_image_a_container_uses_is_never_called_old() -> None:
    old = (NOW - timedelta(days=90)).isoformat()
    sections = {
        "images": {
            "items": [
                {"id": "sha256:aaa", "tags": ["redis:6"], "size_mb": 100, "created": old},
                {"id": "sha256:bbb", "tags": ["old:1"], "size_mb": 50, "created": old},
                {"id": "sha256:ccc", "tags": [], "size_mb": 10, "created": "garbage"},
            ]
        },
        "containers": {"items": [{"name": "cache", "image": "redis:6", "image_id": "sha256:aaa"}]},
    }

    item = found(inputs(sections))[(Rule.OLD_DOCKER_IMAGES, "docker")]

    assert item.evidence["count"] == 1  # type: ignore[attr-defined]
    assert item.saves_mb == 50  # type: ignore[attr-defined]
