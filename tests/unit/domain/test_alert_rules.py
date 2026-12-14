"""The alert state machine (`MACHINE_INSIGHT_PLAN` 3.3): told once per crossing, never guessed."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from src.app.domain.fleet.alerts import (
    AlertMetric,
    AlertRow,
    AlertRule,
    MachineReading,
    next_row,
)
from src.app.domain.workspaces.value_objects import WorkspaceId

START = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
MACHINE = uuid4()


def rule(
    metric: AlertMetric = AlertMetric.CPU, for_minutes: int = 3, **kwargs: object
) -> AlertRule:
    return AlertRule(WorkspaceId(uuid4()), "r", metric, ">", 90, for_minutes, **kwargs)  # type: ignore[arg-type]


def reading(
    at: datetime, *, cpu: float | None = 95, seen: datetime | None = None, beat: int | None = 30
) -> MachineReading:
    return MachineReading(
        MACHINE,
        "web-1",
        seen or at,
        beat,
        None if cpu is None else at,
        {"cpu_avg": cpu},
    )


def walk(subject: AlertRule, cpus: list[float | None]) -> list[str | None]:
    events: list[str | None] = []
    row: AlertRow | None = None
    for minute, cpu in enumerate(cpus):
        now = START + timedelta(minutes=minute)
        row, event = next_row(subject, reading(now, cpu=cpu, seen=now), row, now)
        events.append(event)
    return events


def test_it_fires_exactly_when_the_violation_has_lasted_for_minutes_and_only_once() -> None:
    assert walk(rule(for_minutes=3), [95, 95, 95, 95, 95, 95]) == [
        None,
        None,
        None,
        "firing",
        None,
        None,
    ]


def test_a_dip_before_the_window_closes_starts_the_count_again() -> None:
    assert walk(rule(for_minutes=3), [95, 95, 10, 95, 95, 95, 95]) == [
        None,
        None,
        None,
        None,
        None,
        None,
        "firing",
    ]


def test_it_resolves_once_and_a_flapping_value_fires_again_afterwards() -> None:
    events = walk(rule(for_minutes=1), [95, 95, 10, 10, 95, 95])

    assert events == [None, "firing", "resolved", None, None, "firing"]


def test_a_missing_sample_neither_fires_nor_resolves() -> None:
    assert walk(rule(for_minutes=1), [95, 95, None, None, 10]) == [
        None,
        "firing",
        None,
        None,
        "resolved",
    ]


def test_a_sample_older_than_three_minutes_is_no_data() -> None:
    now = START + timedelta(minutes=10)
    stale = MachineReading(MACHINE, "web-1", now, 30, START, {"cpu_avg": 99})

    row, event = next_row(rule(for_minutes=1), stale, None, now)

    assert (row, event) == (None, None)


def test_silence_follows_the_agents_own_cadence_not_a_fixed_number() -> None:
    silent = rule(AlertMetric.SILENT, for_minutes=0)
    last_seen = START

    quick = MachineReading(MACHINE, "a", last_seen, 30, None, {})
    old_agent = MachineReading(MACHINE, "b", last_seen, None, None, {})
    after_two_minutes = START + timedelta(minutes=2)

    assert next_row(silent, quick, None, after_two_minutes)[1] == "firing"
    assert next_row(silent, old_agent, None, after_two_minutes)[1] is None
    assert next_row(silent, old_agent, None, START + timedelta(minutes=16))[1] == "firing"


def test_memory_and_load_are_ratios_and_a_disk_rule_can_name_its_mount() -> None:
    memory = rule(AlertMetric.MEMORY_PERCENT, for_minutes=1)
    load = rule(AlertMetric.LOAD_PER_CPU, for_minutes=1)
    data = rule(AlertMetric.DISK_PERCENT, for_minutes=1, mount="/data")
    values = {
        "mem_used_mb": 960,
        "mem_total_mb": 1000,
        "load1": 4.0,
        "cores": 4,
        "disks": [
            {"mount": "/", "used_percent": 97},
            {"mount": "/data", "used_percent": 40},
        ],
    }
    machine = MachineReading(MACHINE, "web-1", START, 30, START, values)

    assert next_row(memory, machine, None, START)[0] is not None
    assert next_row(load, machine, None, START)[0] is None
    assert next_row(data, machine, None, START)[0] is None
