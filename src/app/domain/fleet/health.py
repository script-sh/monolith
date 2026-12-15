"""The health score of a machine (`MACHINE_INSIGHT_PLAN` 7.1): five categories, each 0-100, and a
weighted overall. A check whose inputs are missing is skipped and counted against coverage, never
deducted; a silent machine has no score."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable
    from datetime import date

CATEGORIES: Final = ("security", "reliability", "performance", "hygiene", "compliance")
WEIGHTS: Final = {
    "security": 30,
    "reliability": 25,
    "performance": 15,
    "hygiene": 15,
    "compliance": 15,
}
CLEANUP_RULES: Final = frozenset({"autoremove", "residual_config", "old_kernel"})
UNUSED_RULES: Final = frozenset({"unused_program", "idle_service"})
UPDATES_BEYOND: Final = 50


@dataclass(frozen=True, slots=True)
class Finding:
    rule: str
    group: str


@dataclass(frozen=True, slots=True)
class HealthInputs:
    online: bool
    findings: tuple[Finding, ...] | None = None
    failed_units: int | None = None
    disk_used_percent: float | None = None
    memory_p95: float | None = None
    cpu_p95: float | None = None
    last_check: str | None = None


@dataclass(frozen=True, slots=True)
class Deduction:
    check: str
    category: str
    points: int
    evidence: str


@dataclass(frozen=True, slots=True)
class Check:
    id: str
    category: str
    available: Callable[[HealthInputs], bool]
    deduct: Callable[[HealthInputs], tuple[int, str] | None]


@dataclass(frozen=True, slots=True)
class Health:
    score: int | None
    grade: str
    categories: dict[str, int]
    deductions: tuple[Deduction, ...] = field(default_factory=tuple)
    coverage: float = 0.0


def grade_of(score: int | None) -> str:
    if score is None:
        return "unknown"
    if score >= 90:
        return "good"
    if score >= 70:
        return "fair"
    if score >= 50:
        return "poor"
    return "critical"


def _count(inputs: HealthInputs, rules: frozenset[str]) -> int:
    return sum(1 for item in inputs.findings or () if item.rule in rules)


def _each(per: int, cap: int, noun: str, count: int) -> tuple[int, str] | None:
    if count == 0:
        return None
    return min(per * count, cap), f"{count} {noun}"


def _scanned(inputs: HealthInputs) -> bool:
    return inputs.findings is not None


def _disk(inputs: HealthInputs) -> tuple[int, str] | None:
    used = inputs.disk_used_percent
    if used is None or used <= 90:
        return None
    return (40 if used > 95 else 20), f"a disk is {used:.0f} % full"


def _updates_pending(inputs: HealthInputs) -> tuple[int, str] | None:
    count = _count(inputs, frozenset({"update"}))
    return (15, f"{count} updates waiting") if count > UPDATES_BEYOND else None


def _drift(inputs: HealthInputs) -> tuple[int, str] | None:
    return (20, "the last drift check found changes") if inputs.last_check == "drift" else None


def _high(value: float | None, label: str, points: int) -> tuple[int, str] | None:
    if value is None or value <= 90:
        return None
    return points, f"{label} at the 95th percentile is {value:.0f} %"


CHECKS: Final = (
    Check(
        "security_updates",
        "security",
        _scanned,
        lambda i: _each(
            3, 20, "security updates waiting", _count(i, frozenset({"security_update"}))
        ),
    ),
    Check(
        "fixable_vulnerabilities",
        "security",
        _scanned,
        lambda i: _each(
            5, 20, "fixable vulnerabilities", _count(i, frozenset({"fixable_vulnerability"}))
        ),
    ),
    Check(
        "public_database_port",
        "security",
        _scanned,
        lambda i: _each(
            15,
            30,
            "database ports open to everyone",
            _count(i, frozenset({"public_database_port"})),
        ),
    ),
    Check(
        "failed_units",
        "reliability",
        lambda i: i.failed_units is not None,
        lambda i: _each(10, 30, "failed units", i.failed_units or 0),
    ),
    Check(
        "reboot_pending",
        "reliability",
        _scanned,
        lambda i: (10, "a reboot is waiting") if _count(i, frozenset({"reboot_pending"})) else None,
    ),
    Check("disk_full", "performance", lambda i: i.disk_used_percent is not None, _disk),
    Check(
        "memory_p95",
        "performance",
        lambda i: i.memory_p95 is not None,
        lambda i: _high(i.memory_p95, "memory", 20),
    ),
    Check(
        "cpu_p95",
        "performance",
        lambda i: i.cpu_p95 is not None,
        lambda i: _high(i.cpu_p95, "CPU", 15),
    ),
    Check(
        "cleanup_items",
        "hygiene",
        _scanned,
        lambda i: _each(1, 20, "things to clean up", _count(i, CLEANUP_RULES)),
    ),
    Check(
        "unused_software",
        "hygiene",
        _scanned,
        lambda i: _each(2, 20, "unused programs or services", _count(i, UNUSED_RULES)),
    ),
    Check("updates_pile", "hygiene", _scanned, _updates_pending),
    Check("drift", "compliance", lambda i: i.last_check is not None, _drift),
)


def assess(inputs: HealthInputs) -> Health:
    if not inputs.online:
        return Health(None, "unknown", {}, (), 0.0)
    deductions: list[Deduction] = []
    evaluated = 0
    for check in CHECKS:
        if not check.available(inputs):
            continue
        evaluated += 1
        found = check.deduct(inputs)
        if found is not None:
            deductions.append(Deduction(check.id, check.category, found[0], found[1]))
    categories = {
        name: max(0, 100 - sum(d.points for d in deductions if d.category == name))
        for name in CATEGORIES
    }
    score = round(sum(categories[name] * WEIGHTS[name] for name in CATEGORIES) / 100)
    deductions.sort(key=lambda item: -item.points)
    return Health(score, grade_of(score), categories, tuple(deductions), evaluated / len(CHECKS))


@dataclass(frozen=True, slots=True)
class DailyHealth:
    day: date
    score: int
    categories: dict[str, int]


class HealthStore(ABC):
    @abstractmethod
    async def last_checks(self, machine_ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
        """The outcome of each machine's latest finished drift check."""

    @abstractmethod
    async def record_day(
        self, machine_id: uuid.UUID, workspace_id: uuid.UUID, day: date, health: Health
    ) -> None: ...

    @abstractmethod
    async def history(self, machine_id: uuid.UUID, days: int, today: date) -> list[DailyHealth]: ...

    @abstractmethod
    async def fleet_history(
        self, workspace_id: uuid.UUID, days: int, today: date
    ) -> list[DailyHealth]: ...
