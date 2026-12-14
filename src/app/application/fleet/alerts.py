"""Alert rules and their evaluation (`MACHINE_INSIGHT_PLAN` 3.3)."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.core.logging.logger import get_logger
from src.app.domain.fleet.alerts import (
    MAX_MUTE_MINUTES,
    MAX_RULES,
    AlertMetric,
    AlertRule,
    AlertRuleLimitError,
    AlertRuleNotFoundError,
    AlertState,
    FeatureOffError,
    OpenAlert,
    Severity,
    next_row,
)
from src.app.domain.fleet.machine import labels_from
from src.app.domain.workspaces.activity import Action
from src.app.domain.workspaces.notifications import NotificationEvent

if TYPE_CHECKING:
    import uuid

    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.workspaces.notifications import Notifier
    from src.app.domain.fleet.alerts import AlertStore
    from src.app.domain.workspaces.activity import ActivityLog
    from src.app.domain.workspaces.value_objects import WorkspaceId

logger = get_logger(__name__)

_UNSET: Any = object()


@dataclass(frozen=True, slots=True)
class RuleDraft:
    name: str
    metric: AlertMetric
    operator: str
    threshold: float
    for_minutes: int
    severity: Severity = Severity.WARNING
    mount: str | None = None
    selector: tuple[str, ...] = ()


class ManageAlerts:
    def __init__(
        self,
        store: AlertStore,
        activity: ActivityLog,
        unit_of_work: UnitOfWork,
        *,
        enabled: bool,
    ) -> None:
        self._store = store
        self._activity = activity
        self._unit_of_work = unit_of_work
        self._enabled = enabled

    def _on(self) -> None:
        if not self._enabled:
            raise FeatureOffError

    async def _rule(
        self, actor: Principal, rule_id: uuid.UUID, permission: Permission
    ) -> AlertRule:
        rule = await self._store.get(rule_id)
        if rule is None:
            raise AlertRuleNotFoundError
        assert_can(actor, rule.workspace_id, permission)
        return rule

    async def rules(self, actor: Principal, workspace_id: WorkspaceId) -> list[AlertRule]:
        self._on()
        assert_can(actor, workspace_id, Permission.VIEW)
        return list(await self._store.rules(workspace_id))

    async def open_alerts(
        self, actor: Principal, workspace_id: WorkspaceId, state: AlertState | None
    ) -> list[OpenAlert]:
        self._on()
        assert_can(actor, workspace_id, Permission.VIEW)
        return list(await self._store.open_alerts(workspace_id, state))

    async def create(
        self, actor: Principal, workspace_id: WorkspaceId, draft: RuleDraft
    ) -> AlertRule:
        self._on()
        assert_can(actor, workspace_id, Permission.MANAGE)
        if await self._store.count(workspace_id) >= MAX_RULES:
            raise AlertRuleLimitError
        rule = AlertRule(
            workspace_id,
            draft.name.strip(),
            draft.metric,
            draft.operator,
            draft.threshold,
            draft.for_minutes,
            draft.severity,
            draft.mount,
            labels_from(list(draft.selector)),
            created_by=actor.user_id.value,
        )
        rule.validate()
        await self._store.add(rule)
        await self._activity.record(
            workspace_id,
            actor.user_id,
            Action.ALERT_RULE_CREATED,
            {"rule_id": str(rule.id), "name": rule.name, "metric": rule.metric.value},
            datetime.now(UTC),
        )
        await self._unit_of_work.commit()
        return rule

    async def update(
        self, actor: Principal, rule_id: uuid.UUID, changes: dict[str, Any]
    ) -> AlertRule:
        self._on()
        rule = await self._rule(actor, rule_id, Permission.MANAGE)
        if "selector" in changes:
            changes = {**changes, "selector": labels_from(list(changes["selector"]))}
        changed = replace(rule, **changes)
        changed.validate()
        await self._store.save(changed)
        await self._activity.record(
            rule.workspace_id,
            actor.user_id,
            Action.ALERT_RULE_CHANGED,
            {"rule_id": str(rule.id), "name": changed.name, "fields": sorted(changes)},
            datetime.now(UTC),
        )
        await self._unit_of_work.commit()
        return changed

    async def delete(self, actor: Principal, rule_id: uuid.UUID) -> None:
        self._on()
        rule = await self._rule(actor, rule_id, Permission.MANAGE)
        await self._store.delete(rule.id)
        await self._activity.record(
            rule.workspace_id,
            actor.user_id,
            Action.ALERT_RULE_REMOVED,
            {"rule_id": str(rule.id), "name": rule.name},
            datetime.now(UTC),
        )
        await self._unit_of_work.commit()

    async def mute(self, actor: Principal, rule_id: uuid.UUID, minutes: int) -> AlertRule:
        self._on()
        rule = await self._rule(actor, rule_id, Permission.MANAGE)
        now = datetime.now(UTC)
        until = None if minutes <= 0 else now + timedelta(minutes=min(minutes, MAX_MUTE_MINUTES))
        muted = replace(rule, muted_until=until)
        await self._store.save(muted)
        await self._activity.record(
            rule.workspace_id,
            actor.user_id,
            Action.ALERT_RULE_MUTED,
            {"rule_id": str(rule.id), "name": rule.name, "minutes": max(minutes, 0)},
            now,
        )
        await self._unit_of_work.commit()
        return muted


@dataclass(frozen=True, slots=True)
class Evaluated:
    fired: int
    resolved: int


class EvaluateAlerts:
    def __init__(
        self,
        store: AlertStore,
        notifier: Notifier,
        unit_of_work: UnitOfWork,
        *,
        enabled: bool,
    ) -> None:
        self._store = store
        self._notifier = notifier
        self._unit_of_work = unit_of_work
        self._enabled = enabled

    async def execute(self, now: datetime | None = None) -> Evaluated:
        if not self._enabled:
            return Evaluated(0, 0)
        at = now or datetime.now(UTC)
        if not await self._store.try_evaluation_lock():
            await self._unit_of_work.rollback()
            return Evaluated(0, 0)
        fired = resolved = 0
        for rule in await self._store.all_rules():
            f, r = await self._evaluate(rule, at)
            fired, resolved = fired + f, resolved + r
        await self._unit_of_work.commit()
        return Evaluated(fired, resolved)

    async def _evaluate(self, rule: AlertRule, now: datetime) -> tuple[int, int]:
        rows = await self._store.rows(rule.id)
        readings = await self._store.readings(rule, now)
        for gone in rows.keys() - {machine.machine_id for machine in readings}:
            await self._store.delete_row(rule.id, gone)
        fired = resolved = 0
        for machine in readings:
            previous = rows.get(machine.machine_id)
            row, event = next_row(rule, machine, previous, now)
            if row is not None and row != previous:
                await self._store.write_row(row)
            if event is None or rule.muted(now):
                continue
            kind = (
                NotificationEvent.ALERT_FIRING
                if event == "firing"
                else NotificationEvent.ALERT_RESOLVED
            )
            await self._notifier.emit(
                rule.workspace_id,
                kind,
                {
                    "rule_id": str(rule.id),
                    "rule": rule.name,
                    "severity": rule.severity.value,
                    "metric": rule.metric.value,
                    "threshold": rule.threshold,
                    "machine_id": str(machine.machine_id),
                    "machine": machine.name,
                    "value": None if row is None else row.last_value,
                },
            )
            if event == "firing":
                fired += 1
            else:
                resolved += 1
        return fired, resolved
