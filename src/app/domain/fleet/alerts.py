"""Alert rules over machine metrics (`MACHINE_INSIGHT_PLAN` 3.3).

A rule is violated by a machine's latest sample; it fires once the violation has lasted
`for_minutes` and resolves on the first sample that no longer violates it."""

from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

from src.app.core.errors.base import ConflictError, NotFoundError, ValidationError
from src.app.domain.fleet.machine import online_window

if TYPE_CHECKING:
    from collections.abc import Sequence

    from src.app.domain.workspaces.value_objects import WorkspaceId

MAX_RULES: Final = 50
MAX_MUTE_MINUTES: Final = 43_200
FRESH_SAMPLE: Final = timedelta(minutes=3)


class AlertMetric(StrEnum):
    CPU = "cpu"
    MEMORY_PERCENT = "memory_percent"
    SWAP_MB = "swap_mb"
    DISK_PERCENT = "disk_percent"
    INODES_PERCENT = "inodes_percent"
    LOAD_PER_CPU = "load_per_cpu"
    SILENT = "silent"


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class AlertState(StrEnum):
    PENDING = "pending"
    FIRING = "firing"


_PERCENT: Final = frozenset(
    {
        AlertMetric.CPU,
        AlertMetric.MEMORY_PERCENT,
        AlertMetric.DISK_PERCENT,
        AlertMetric.INODES_PERCENT,
    }
)
_PER_DISK: Final = frozenset({AlertMetric.DISK_PERCENT, AlertMetric.INODES_PERCENT})


class AlertRuleNotFoundError(NotFoundError):
    code = "alert_rule_not_found"

    def __init__(self) -> None:
        super().__init__("No such alert rule.")


class AlertRuleLimitError(ConflictError):
    code = "alert_rule_limit"

    def __init__(self) -> None:
        super().__init__(f"A workspace holds at most {MAX_RULES} alert rules.")


class InvalidAlertRuleError(ValidationError):
    code = "invalid_alert_rule"
    field = "rule"


class FeatureOffError(NotFoundError):
    code = "feature_off"

    def __init__(self) -> None:
        super().__init__("This feature is switched off on this server.")


@dataclass(slots=True)
class AlertRule:
    workspace_id: WorkspaceId
    name: str
    metric: AlertMetric
    operator: str
    threshold: float
    for_minutes: int
    severity: Severity = Severity.WARNING
    mount: str | None = None
    selector: dict[str, str] = field(default_factory=dict)
    muted_until: datetime | None = None
    created_by: int | None = None
    created_at: datetime | None = None
    id: uuid.UUID = field(default_factory=uuid.uuid4)

    def muted(self, now: datetime) -> bool:
        return self.muted_until is not None and self.muted_until > now

    def violated_by(self, value: float) -> bool:
        return value > self.threshold if self.operator == ">" else value < self.threshold

    def validate(self) -> None:
        if self.operator not in (">", "<"):
            raise InvalidAlertRuleError("The operator is '>' or '<'.")
        if not self.name.strip() or len(self.name) > 100:
            raise InvalidAlertRuleError("A rule name is 1-100 characters.")
        if self.metric is AlertMetric.SILENT:
            if self.for_minutes != 0 or self.operator != ">":
                raise InvalidAlertRuleError("A silent rule fires at once: for_minutes is 0.")
        elif not 1 <= self.for_minutes <= 1440:
            raise InvalidAlertRuleError("for_minutes is 1-1440.")
        if self.metric in _PERCENT and not 0 <= self.threshold <= 100:
            raise InvalidAlertRuleError("A percentage threshold is 0-100.")
        if self.metric not in _PER_DISK and self.mount is not None:
            raise InvalidAlertRuleError("Only disk and inode rules name a mount.")
        if self.mount is not None and not self.mount.startswith("/"):
            raise InvalidAlertRuleError("A mount starts with '/'.")


@dataclass(frozen=True, slots=True)
class MachineReading:
    machine_id: uuid.UUID
    name: str
    last_seen_at: datetime | None
    heartbeat_seconds: int | None
    sampled_at: datetime | None
    values: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Reading:
    violated: bool
    value: float | None


def read(rule: AlertRule, machine: MachineReading, now: datetime) -> Reading | None:
    """None means no data: the state is left as it was rather than guessed."""
    if rule.metric is AlertMetric.SILENT:
        if machine.last_seen_at is None:
            return None
        silent = now - machine.last_seen_at > online_window(machine.heartbeat_seconds)
        return Reading(silent, None)
    if machine.sampled_at is None or now - machine.sampled_at > FRESH_SAMPLE:
        return None
    value = _value(rule, machine.values)
    if value is None:
        return None
    return Reading(rule.violated_by(value), value)


def _value(rule: AlertRule, values: dict[str, Any]) -> float | None:
    metric = rule.metric
    if metric is AlertMetric.CPU:
        return _number(values.get("cpu_avg"))
    if metric is AlertMetric.SWAP_MB:
        return _number(values.get("swap_used_mb"))
    if metric is AlertMetric.MEMORY_PERCENT:
        used, total = _number(values.get("mem_used_mb")), _number(values.get("mem_total_mb"))
        return None if used is None or not total else used * 100 / total
    if metric is AlertMetric.LOAD_PER_CPU:
        load, cores = _number(values.get("load1")), values.get("cores") or 0
        return None if load is None or not cores else load / cores
    key = "used_percent" if metric is AlertMetric.DISK_PERCENT else "inodes_used_percent"
    found = [
        float(disk[key])
        for disk in values.get("disks") or []
        if disk.get(key) is not None and (rule.mount is None or disk.get("mount") == rule.mount)
    ]
    return max(found, default=None)


def _number(value: Any) -> float | None:
    return None if value is None else float(value)


@dataclass(frozen=True, slots=True)
class AlertRow:
    rule_id: uuid.UUID
    machine_id: uuid.UUID
    pending_since: datetime | None
    firing_since: datetime | None
    resolved_at: datetime | None
    last_value: float | None


@dataclass(frozen=True, slots=True)
class OpenAlert:
    rule: AlertRule
    machine_id: uuid.UUID
    machine_name: str
    state: AlertState
    since: datetime
    value: float | None


@dataclass(frozen=True, slots=True)
class Transition:
    rule: AlertRule
    machine_id: uuid.UUID
    machine_name: str
    event: str
    value: float | None
    row: AlertRow


def next_row(
    rule: AlertRule, machine: MachineReading, previous: AlertRow | None, now: datetime
) -> tuple[AlertRow | None, str | None]:
    """One evaluation of one machine; the second item is `firing` or `resolved` when the state
    crossed that line on this very evaluation, which is the only time anyone is told."""
    reading = read(rule, machine, now)
    if reading is None:
        return previous, None
    base = previous or AlertRow(rule.id, machine.machine_id, None, None, None, None)
    if not reading.violated:
        if base.firing_since is not None:
            return AlertRow(rule.id, machine.machine_id, None, None, now, reading.value), "resolved"
        if base.pending_since is not None:
            return AlertRow(rule.id, machine.machine_id, None, None, None, reading.value), None
        return previous, None
    pending_since = base.pending_since or now
    if base.firing_since is not None:
        return AlertRow(
            rule.id, machine.machine_id, pending_since, base.firing_since, None, reading.value
        ), None
    if now - pending_since >= timedelta(minutes=rule.for_minutes):
        return AlertRow(
            rule.id, machine.machine_id, pending_since, now, None, reading.value
        ), "firing"
    return AlertRow(rule.id, machine.machine_id, pending_since, None, None, reading.value), None


class AlertStore(ABC):
    @abstractmethod
    async def add(self, rule: AlertRule) -> None: ...

    @abstractmethod
    async def get(self, rule_id: uuid.UUID) -> AlertRule | None: ...

    @abstractmethod
    async def save(self, rule: AlertRule) -> None: ...

    @abstractmethod
    async def delete(self, rule_id: uuid.UUID) -> None: ...

    @abstractmethod
    async def count(self, workspace_id: WorkspaceId) -> int: ...

    @abstractmethod
    async def rules(self, workspace_id: WorkspaceId) -> Sequence[AlertRule]: ...

    @abstractmethod
    async def all_rules(self) -> Sequence[AlertRule]: ...

    @abstractmethod
    async def readings(self, rule: AlertRule, now: datetime) -> Sequence[MachineReading]: ...

    @abstractmethod
    async def rows(self, rule_id: uuid.UUID) -> dict[uuid.UUID, AlertRow]: ...

    @abstractmethod
    async def write_row(self, row: AlertRow) -> None: ...

    @abstractmethod
    async def delete_row(self, rule_id: uuid.UUID, machine_id: uuid.UUID) -> None: ...

    @abstractmethod
    async def open_alerts(
        self, workspace_id: WorkspaceId, state: AlertState | None
    ) -> Sequence[OpenAlert]: ...

    @abstractmethod
    async def try_evaluation_lock(self) -> bool: ...


def utcnow() -> datetime:
    return datetime.now(UTC)


def default_rules(workspace_id: WorkspaceId) -> list[AlertRule]:
    return [
        AlertRule(workspace_id, "Disk almost full", AlertMetric.DISK_PERCENT, ">", 90, 5),
        AlertRule(workspace_id, "Machine silent", AlertMetric.SILENT, ">", 0, 0, Severity.CRITICAL),
        AlertRule(workspace_id, "Memory almost exhausted", AlertMetric.MEMORY_PERCENT, ">", 95, 10),
    ]
