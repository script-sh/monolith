from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert

from src.app.domain.operators.operator import (
    KeyHolder,
    Limits,
    NewEvent,
    Operator,
    OperatorEvent,
    OperatorEventLog,
    OperatorKey,
    OperatorKind,
    OperatorRepository,
    OperatorState,
    RiskClass,
    TurnReads,
)
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.infrastructure.persistence.sqlalchemy.models.operator_model import (
    OperatorEventModel,
    OperatorKeyModel,
    OperatorModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.policy_model import (
    WorkspacePolicyModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.user_model import UserModel

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime, timedelta

    from sqlalchemy.ext.asyncio import AsyncSession


def _key(model: OperatorKeyModel) -> OperatorKey:
    return OperatorKey(
        id=model.id,
        operator_id=model.operator_id,
        prefix=model.prefix,
        created_at=model.created_at,
        last_used_at=model.last_used_at,
        revoked_at=model.revoked_at,
    )


def _operator(
    model: OperatorModel, username: str | None, keys: Sequence[OperatorKeyModel]
) -> Operator:
    return Operator(
        id=model.id,
        workspace_id=WorkspaceId(model.workspace_id),
        name=model.name,
        state=OperatorState(model.state),
        risk_ceiling=RiskClass(model.risk_ceiling),
        capabilities=None if model.capabilities is None else tuple(model.capabilities),
        selector=None if model.selector is None else dict(model.selector),
        playbook_ids=None if model.playbook_ids is None else tuple(model.playbook_ids),
        limits=Limits.parse(model.limits),
        created_by_user_id=model.created_by_user_id,
        created_by_username=username,
        created_at=model.created_at,
        revoked_at=model.revoked_at,
        keys=[_key(key) for key in keys],
        kind=OperatorKind(model.kind),
    )


def _columns(operator: Operator) -> dict[str, object]:
    return {
        "name": operator.name,
        "state": operator.state.value,
        "risk_ceiling": operator.risk_ceiling.value,
        "capabilities": None if operator.capabilities is None else list(operator.capabilities),
        "selector": operator.selector,
        "playbook_ids": None if operator.playbook_ids is None else list(operator.playbook_ids),
        "limits": operator.limits.document(),
        "revoked_at": operator.revoked_at,
    }


class SqlAlchemyOperatorRepository(OperatorRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lock_workspace(self, workspace_id: WorkspaceId) -> None:
        await self._session.execute(
            text("SELECT 1 FROM workspaces WHERE id = :id FOR UPDATE"), {"id": workspace_id.value}
        )

    async def share_workspace(self, workspace_id: WorkspaceId) -> None:
        await self._session.execute(
            text("SELECT 1 FROM workspaces WHERE id = :id FOR SHARE"), {"id": workspace_id.value}
        )

    async def lock_operator(self, operator_id: uuid.UUID, *, share: bool) -> None:
        mode = "SHARE" if share else "UPDATE"
        await self._session.execute(
            text(f"SELECT 1 FROM operators WHERE id = :id FOR {mode}"), {"id": operator_id}
        )

    async def count_live(self, workspace_id: WorkspaceId) -> int:
        return int(
            await self._session.scalar(
                select(func.count())
                .select_from(OperatorModel)
                .where(
                    OperatorModel.workspace_id == workspace_id.value,
                    OperatorModel.revoked_at.is_(None),
                    OperatorModel.kind == OperatorKind.EXTERNAL.value,
                )
            )
            or 0
        )

    async def name_taken(
        self, workspace_id: WorkspaceId, name: str, other_than: uuid.UUID | None
    ) -> bool:
        query = select(OperatorModel.id).where(
            OperatorModel.workspace_id == workspace_id.value,
            OperatorModel.revoked_at.is_(None),
            OperatorModel.kind == OperatorKind.EXTERNAL.value,
            func.lower(OperatorModel.name) == name.lower(),
        )
        if other_than is not None:
            query = query.where(OperatorModel.id != other_than)
        return await self._session.scalar(query.limit(1)) is not None

    async def add(self, operator: Operator) -> None:
        self._session.add(
            OperatorModel(
                id=operator.id,
                workspace_id=operator.workspace_id.value,
                created_by_user_id=operator.created_by_user_id,
                kind=operator.kind.value,
                **_columns(operator),
            )
        )
        await self._session.flush()

    async def save(self, operator: Operator) -> None:
        await self._session.execute(
            update(OperatorModel)
            .where(OperatorModel.id == operator.id)
            .values(**_columns(operator), updated_at=func.now())
        )

    async def get(self, operator_id: uuid.UUID) -> Operator | None:
        row = (
            await self._session.execute(
                select(OperatorModel, UserModel.username)
                .outerjoin(UserModel, UserModel.id == OperatorModel.created_by_user_id)
                .where(OperatorModel.id == operator_id)
            )
        ).first()
        if row is None:
            return None
        return _operator(row[0], row[1], await self._keys([operator_id]))

    async def list_for(self, workspace_id: WorkspaceId) -> list[Operator]:
        rows = (
            await self._session.execute(
                select(OperatorModel, UserModel.username)
                .outerjoin(UserModel, UserModel.id == OperatorModel.created_by_user_id)
                .where(OperatorModel.workspace_id == workspace_id.value)
                .order_by(OperatorModel.revoked_at.is_not(None), OperatorModel.created_at.desc())
            )
        ).all()
        keys = await self._keys([row[0].id for row in rows])
        return [
            _operator(row[0], row[1], [key for key in keys if key.operator_id == row[0].id])
            for row in rows
        ]

    async def _keys(self, operator_ids: list[uuid.UUID]) -> list[OperatorKeyModel]:
        if not operator_ids:
            return []
        return list(
            await self._session.scalars(
                select(OperatorKeyModel)
                .where(OperatorKeyModel.operator_id.in_(operator_ids))
                .order_by(OperatorKeyModel.created_at.desc())
            )
        )

    async def add_key(self, operator_id: uuid.UUID, key_hash: str, prefix: str) -> OperatorKey:
        model = OperatorKeyModel(
            id=uuid.uuid7(), operator_id=operator_id, hash=key_hash, prefix=prefix
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return _key(model)

    async def revoke_key(self, operator_id: uuid.UUID, key_id: uuid.UUID) -> bool | None:
        model = await self._session.get(OperatorKeyModel, key_id)
        if model is None or model.operator_id != operator_id:
            return None
        if model.revoked_at is not None:
            return False
        model.revoked_at = func.now()
        await self._session.flush()
        return True

    async def revoke_all_keys(self, operator_id: uuid.UUID) -> None:
        await self._session.execute(
            update(OperatorKeyModel)
            .where(
                OperatorKeyModel.operator_id == operator_id, OperatorKeyModel.revoked_at.is_(None)
            )
            .values(revoked_at=func.now())
        )

    async def by_key(self, key_hash: str) -> KeyHolder | None:
        key = await self._session.scalar(
            select(OperatorKeyModel).where(OperatorKeyModel.hash == key_hash)
        )
        if key is None:
            return None
        operator = await self.get(key.operator_id)
        if operator is None:
            return None
        return KeyHolder(key.id, key.revoked_at is not None, operator)

    async def touch_key(self, key_id: uuid.UUID, older_than: timedelta) -> None:
        await self._session.execute(
            text(
                "UPDATE operator_keys SET last_used_at = now() WHERE id = :id "
                "AND (last_used_at IS NULL OR last_used_at < now() - :older)"
            ),
            {"id": key_id, "older": older_than},
        )

    async def key_live(self, key_id: uuid.UUID) -> bool:
        return (
            await self._session.scalar(
                select(OperatorKeyModel.id).where(
                    OperatorKeyModel.id == key_id, OperatorKeyModel.revoked_at.is_(None)
                )
            )
            is not None
        )

    async def frozen(self, workspace_id: WorkspaceId) -> bool:
        return bool(
            await self._session.scalar(
                select(WorkspacePolicyModel.operators_frozen).where(
                    WorkspacePolicyModel.workspace_id == workspace_id.value
                )
            )
        )

    async def set_frozen(self, workspace_id: WorkspaceId, frozen: bool) -> None:
        await self._session.execute(
            insert(WorkspacePolicyModel)
            .values(workspace_id=workspace_id.value, analysis_gate="off", operators_frozen=frozen)
            .on_conflict_do_update(
                index_elements=[WorkspacePolicyModel.workspace_id],
                set_={"operators_frozen": frozen},
            )
        )

    async def live_assistant(self, workspace_id: WorkspaceId) -> Operator | None:
        found = await self._session.scalar(
            select(OperatorModel.id).where(
                OperatorModel.workspace_id == workspace_id.value,
                OperatorModel.kind == OperatorKind.ASSISTANT.value,
                OperatorModel.revoked_at.is_(None),
            )
        )
        return None if found is None else await self.get(found)

    async def assistant_off(self, workspace_id: WorkspaceId) -> bool:
        return bool(
            await self._session.scalar(
                select(WorkspacePolicyModel.assistant_off).where(
                    WorkspacePolicyModel.workspace_id == workspace_id.value
                )
            )
        )

    async def set_assistant_off(self, workspace_id: WorkspaceId, off: bool) -> None:
        await self._session.execute(
            insert(WorkspacePolicyModel)
            .values(workspace_id=workspace_id.value, analysis_gate="off", assistant_off=off)
            .on_conflict_do_update(
                index_elements=[WorkspacePolicyModel.workspace_id], set_={"assistant_off": off}
            )
        )


class SqlAlchemyOperatorEventLog(OperatorEventLog):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(self, event: NewEvent) -> None:
        self._session.add(
            OperatorEventModel(
                id=uuid.uuid7(),
                workspace_id=event.workspace_id.value,
                operator_id=event.operator_id,
                key_id=event.key_id,
                capability=event.capability[:100],
                risk=None if event.risk is None else event.risk.value,
                outcome=event.outcome,
                code=event.code,
                duration_ms=event.duration_ms,
                session_id=event.session_id,
                machine_ids=list(event.machine_ids) or None,
            )
        )
        await self._session.flush()

    async def page(
        self, operator_id: uuid.UUID, limit: int, offset: int
    ) -> tuple[Sequence[OperatorEvent], int]:
        total = await self._session.scalar(
            select(func.count())
            .select_from(OperatorEventModel)
            .where(OperatorEventModel.operator_id == operator_id)
        )
        rows = await self._session.scalars(
            select(OperatorEventModel)
            .where(OperatorEventModel.operator_id == operator_id)
            .order_by(OperatorEventModel.created_at.desc(), OperatorEventModel.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return [
            OperatorEvent(
                id=row.id,
                created_at=row.created_at,
                capability=row.capability,
                risk=row.risk,
                outcome=row.outcome,
                code=row.code,
                duration_ms=row.duration_ms,
                session_id=row.session_id,
            )
            for row in rows
        ], int(total or 0)

    async def maintain(self) -> None:
        await self._session.execute(text("SELECT operator_events_maintain()"))

    async def turn_reads(
        self,
        operator_id: uuid.UUID,
        session_id: uuid.UUID,
        since: datetime | None,
        machine_limit: int,
    ) -> TurnReads:
        window = {"operator": operator_id, "session": session_id, "since": since}
        scope = (
            "operator_id = :operator AND session_id = :session AND outcome = 'ok' "
            "AND (CAST(:since AS timestamptz) IS NULL OR created_at >= :since)"
        )
        names = (
            await self._session.execute(
                text(
                    "SELECT capability FROM operator_events WHERE "
                    + scope
                    + " GROUP BY capability ORDER BY min(created_at), capability"
                ),
                window,
            )
        ).scalars()
        machines = (
            await self._session.execute(
                text(
                    "WITH read AS (SELECT DISTINCT unnest(machine_ids) AS id "
                    "FROM operator_events WHERE " + scope + ") "
                    "SELECT read.id, coalesce(m.name, '') AS name, count(*) OVER () AS total "
                    "FROM read LEFT JOIN machines m ON m.id = read.id "
                    "ORDER BY m.name NULLS LAST, read.id LIMIT :limit"
                ),
                {**window, "limit": machine_limit},
            )
        ).all()
        total = int(machines[0].total) if machines else 0
        return TurnReads(
            capabilities=tuple(names),
            machines=tuple((row.id, row.name) for row in machines),
            more_machines=max(total - len(machines), 0),
        )
