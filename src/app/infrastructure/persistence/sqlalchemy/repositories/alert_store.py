from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.postgresql import insert

from src.app.domain.fleet.alerts import (
    AlertMetric,
    AlertRow,
    AlertRule,
    AlertState,
    AlertStore,
    MachineReading,
    OpenAlert,
    Severity,
)
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.infrastructure.persistence.sqlalchemy.models.alert_model import (
    AlertRuleModel,
    AlertStateModel,
)

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession

EVALUATION_LOCK: Final = 7_340_211_001

_READINGS: Final = text(
    """
SELECT m.id, m.name, m.last_seen_at, m.heartbeat_seconds, s.at, s.cpu_avg, s.mem_used_mb,
       s.mem_total_mb, s.swap_used_mb, s.load1, cardinality(s.cpu_per_core), s.disks
FROM machines m
LEFT JOIN LATERAL (
  SELECT at, cpu_avg, mem_used_mb, mem_total_mb, swap_used_mb, load1, cpu_per_core, disks
  FROM machine_metrics
  WHERE machine_id = m.id AND at >= CAST(:now AS timestamptz) - interval '3 minutes'
  ORDER BY at DESC LIMIT 1
) s ON true
WHERE m.workspace_id = :workspace AND m.revoked_at IS NULL AND m.labels @> CAST(:selector AS jsonb)
"""
)


def _rule(model: AlertRuleModel) -> AlertRule:
    return AlertRule(
        id=model.id,
        workspace_id=WorkspaceId(model.workspace_id),
        name=model.name,
        metric=AlertMetric(model.metric),
        operator=model.operator,
        threshold=float(model.threshold),
        for_minutes=model.for_minutes,
        severity=Severity(model.severity),
        mount=model.mount,
        selector=dict(model.selector),
        muted_until=model.muted_until,
        created_by=model.created_by,
        created_at=model.created_at,
    )


def _row(model: AlertStateModel) -> AlertRow:
    return AlertRow(
        model.rule_id,
        model.machine_id,
        model.pending_since,
        model.firing_since,
        model.resolved_at,
        model.last_value,
    )


class SqlAlchemyAlertStore(AlertStore):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, rule: AlertRule) -> None:
        self._session.add(
            AlertRuleModel(
                id=rule.id,
                workspace_id=rule.workspace_id.value,
                name=rule.name,
                metric=rule.metric.value,
                operator=rule.operator,
                threshold=rule.threshold,
                for_minutes=rule.for_minutes,
                mount=rule.mount,
                selector=rule.selector,
                severity=rule.severity.value,
                muted_until=rule.muted_until,
                created_by=rule.created_by,
            )
        )
        await self._session.flush()

    async def get(self, rule_id: uuid.UUID) -> AlertRule | None:
        model = await self._session.get(AlertRuleModel, rule_id)
        return None if model is None else _rule(model)

    async def save(self, rule: AlertRule) -> None:
        model = await self._session.get(AlertRuleModel, rule.id)
        if model is None:
            return
        model.name = rule.name
        model.metric = rule.metric.value
        model.operator = rule.operator
        model.threshold = rule.threshold
        model.for_minutes = rule.for_minutes
        model.mount = rule.mount
        model.selector = rule.selector
        model.severity = rule.severity.value
        model.muted_until = rule.muted_until
        await self._session.flush()

    async def delete(self, rule_id: uuid.UUID) -> None:
        await self._session.execute(delete(AlertRuleModel).where(AlertRuleModel.id == rule_id))

    async def count(self, workspace_id: WorkspaceId) -> int:
        return int(
            await self._session.scalar(
                select(func.count())
                .select_from(AlertRuleModel)
                .where(AlertRuleModel.workspace_id == workspace_id.value)
            )
            or 0
        )

    async def rules(self, workspace_id: WorkspaceId) -> Sequence[AlertRule]:
        found = await self._session.scalars(
            select(AlertRuleModel)
            .where(AlertRuleModel.workspace_id == workspace_id.value)
            .order_by(AlertRuleModel.created_at, AlertRuleModel.id)
        )
        return [_rule(model) for model in found]

    async def all_rules(self) -> Sequence[AlertRule]:
        found = await self._session.scalars(select(AlertRuleModel).order_by(AlertRuleModel.id))
        return [_rule(model) for model in found]

    async def readings(self, rule: AlertRule, now: datetime) -> Sequence[MachineReading]:
        result = await self._session.execute(
            _READINGS,
            {
                "workspace": rule.workspace_id.value,
                "selector": json.dumps(rule.selector),
                "now": now,
            },
        )
        readings = []
        for row in result.all():
            values: dict[str, Any] = {
                "cpu_avg": row[5],
                "mem_used_mb": row[6],
                "mem_total_mb": row[7],
                "swap_used_mb": row[8],
                "load1": row[9],
                "cores": row[10],
                "disks": row[11] or [],
            }
            readings.append(MachineReading(row[0], row[1], row[2], row[3], row[4], values))
        return readings

    async def rows(self, rule_id: uuid.UUID) -> dict[uuid.UUID, AlertRow]:
        found = await self._session.scalars(
            select(AlertStateModel).where(AlertStateModel.rule_id == rule_id)
        )
        return {model.machine_id: _row(model) for model in found}

    async def write_row(self, row: AlertRow) -> None:
        values = {
            "pending_since": row.pending_since,
            "firing_since": row.firing_since,
            "resolved_at": row.resolved_at,
            "last_value": row.last_value,
        }
        await self._session.execute(
            insert(AlertStateModel)
            .values(rule_id=row.rule_id, machine_id=row.machine_id, **values)
            .on_conflict_do_update(index_elements=["rule_id", "machine_id"], set_=values)
        )

    async def delete_row(self, rule_id: uuid.UUID, machine_id: uuid.UUID) -> None:
        await self._session.execute(
            delete(AlertStateModel).where(
                AlertStateModel.rule_id == rule_id, AlertStateModel.machine_id == machine_id
            )
        )

    async def open_alerts(
        self, workspace_id: WorkspaceId, state: AlertState | None
    ) -> Sequence[OpenAlert]:
        result = await self._session.execute(
            text(
                "SELECT s.rule_id, s.machine_id, m.name, s.pending_since, s.firing_since, "
                "s.last_value FROM alert_states s JOIN alert_rules r ON r.id = s.rule_id "
                "JOIN machines m ON m.id = s.machine_id "
                "WHERE r.workspace_id = :workspace AND m.revoked_at IS NULL "
                "AND (s.firing_since IS NOT NULL OR s.pending_since IS NOT NULL) "
                "ORDER BY coalesce(s.firing_since, s.pending_since) DESC"
            ),
            {"workspace": workspace_id.value},
        )
        rules = {rule.id: rule for rule in await self.rules(workspace_id)}
        alerts = []
        for rule_id, machine_id, name, pending, firing, value in result.all():
            found_state = AlertState.FIRING if firing is not None else AlertState.PENDING
            if state is not None and state is not found_state:
                continue
            alerts.append(
                OpenAlert(
                    rules[rule_id],
                    machine_id,
                    name,
                    found_state,
                    firing or pending,
                    None if value is None else float(value),
                )
            )
        return alerts

    async def try_evaluation_lock(self) -> bool:
        return bool(
            await self._session.scalar(
                text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": EVALUATION_LOCK}
            )
        )
