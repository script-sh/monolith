from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, or_, select

from src.app.domain.fleet.facts import merged_document
from src.app.domain.fleet.machine import (
    ONLINE_WINDOW,
    Machine,
    MachineListing,
    MachineQuery,
    MachineRepository,
)
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.infrastructure.persistence.sqlalchemy.models.blob_model import BlobModel
from src.app.infrastructure.persistence.sqlalchemy.models.fleet_model import MachineModel
from src.app.infrastructure.persistence.sqlalchemy.models.machine_model import MachineTokenModel

if TYPE_CHECKING:
    from datetime import datetime
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession


def _entity(model: MachineModel) -> Machine:
    return Machine(
        id=model.id,
        workspace_id=WorkspaceId(model.workspace_id),
        name=model.name,
        labels=dict(model.labels),
        credential_hash=model.credential_hash,
        credential_prefix=model.credential_prefix,
        token_id=model.token_id,
        enrolled_at=model.enrolled_at,
        last_seen_at=model.last_seen_at,
        last_address=None if model.last_address is None else str(model.last_address),
        agent_version=model.agent_version,
        facts_hash=model.facts_hash,
        facts_volatile=model.facts_volatile,
        facts_hostname=model.facts_hostname,
        facts_os_id=model.facts_os_id,
        facts_os_version_id=model.facts_os_version_id,
        facts_arch=model.facts_arch,
        facts_at=model.facts_at,
        revoked_at=model.revoked_at,
    )


class SqlAlchemyMachineRepository(MachineRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, machine: Machine, facts: dict[str, Any] | None) -> None:
        self._session.add(
            MachineModel(
                id=machine.id,
                workspace_id=machine.workspace_id.value,
                name=machine.name,
                labels=machine.labels,
                token_id=machine.token_id,
                credential_hash=machine.credential_hash,
                credential_prefix=machine.credential_prefix,
                enrolled_at=machine.enrolled_at,
                last_seen_at=machine.last_seen_at,
                facts=facts,
                facts_hash=machine.facts_hash,
                facts_volatile=machine.facts_volatile,
                facts_hostname=machine.facts_hostname,
                facts_os_id=machine.facts_os_id,
                facts_os_version_id=machine.facts_os_version_id,
                facts_arch=machine.facts_arch,
                facts_at=machine.facts_at,
                agent_version=machine.agent_version,
            )
        )
        await self._session.flush()

    async def get(self, machine_id: UUID) -> MachineListing | None:
        row = (
            await self._session.execute(
                select(MachineModel, MachineTokenModel.name)
                .outerjoin(MachineTokenModel, MachineTokenModel.id == MachineModel.token_id)
                .where(MachineModel.id == machine_id)
            )
        ).first()
        return None if row is None else MachineListing(_entity(row[0]), row[1])

    async def by_credential(self, credential_hash: str) -> Machine | None:
        model = await self._session.scalar(
            select(MachineModel).where(MachineModel.credential_hash == credential_hash)
        )
        return None if model is None else _entity(model)

    async def count_live(self, workspace_id: WorkspaceId) -> int:
        return int(
            await self._session.scalar(
                select(func.count())
                .select_from(MachineModel)
                .where(
                    MachineModel.workspace_id == workspace_id.value,
                    MachineModel.revoked_at.is_(None),
                )
            )
            or 0
        )

    async def browse(
        self, workspace_id: WorkspaceId, query: MachineQuery, now: datetime
    ) -> tuple[list[MachineListing], int]:
        conditions = [MachineModel.workspace_id == workspace_id.value]
        if query.selector.pairs:
            conditions.append(MachineModel.labels.contains(query.selector.pairs))
        if query.text:
            pattern = (
                "%" + query.text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            )
            conditions.append(
                or_(
                    MachineModel.name.ilike(pattern, escape="\\"),
                    MachineModel.facts_hostname.ilike(pattern, escape="\\"),
                )
            )
        if query.status == "revoked":
            conditions.append(MachineModel.revoked_at.is_not(None))
        else:
            conditions.append(MachineModel.revoked_at.is_(None))
            if query.status == "online":
                conditions.append(MachineModel.last_seen_at >= now - ONLINE_WINDOW)
            elif query.status == "offline":
                conditions.append(
                    or_(
                        MachineModel.last_seen_at.is_(None),
                        MachineModel.last_seen_at < now - ONLINE_WINDOW,
                    )
                )
        total = int(
            await self._session.scalar(
                select(func.count()).select_from(MachineModel).where(*conditions)
            )
            or 0
        )
        rows = await self._session.execute(
            select(MachineModel, MachineTokenModel.name)
            .outerjoin(MachineTokenModel, MachineTokenModel.id == MachineModel.token_id)
            .where(*conditions)
            .order_by(MachineModel.name, MachineModel.id)
            .limit(query.limit)
            .offset(query.offset)
        )
        return [MachineListing(_entity(model), token) for model, token in rows.tuples()], total

    async def save(self, machine: Machine, facts: dict[str, Any] | None = None) -> None:
        model = await self._session.get(MachineModel, machine.id)
        if model is None:
            return
        model.name = machine.name
        model.labels = machine.labels
        model.last_seen_at = machine.last_seen_at
        model.last_address = machine.last_address
        model.agent_version = machine.agent_version
        if facts is not None:
            model.facts = facts
        model.facts_hash = machine.facts_hash
        model.facts_volatile = machine.facts_volatile
        model.facts_hostname = machine.facts_hostname
        model.facts_os_id = machine.facts_os_id
        model.facts_os_version_id = machine.facts_os_version_id
        model.facts_arch = machine.facts_arch
        model.facts_at = machine.facts_at
        model.revoked_at = machine.revoked_at
        await self._session.flush()

    async def facts_of(self, machine: Machine) -> dict[str, Any] | None:
        if machine.facts_hash is not None and machine.facts_volatile is not None:
            stable = await self._session.scalar(
                select(BlobModel.data).where(BlobModel.hash == machine.facts_hash)
            )
            if stable is not None:
                return merged_document(json.loads(stable), machine.facts_volatile)
        return await self._session.scalar(
            select(MachineModel.facts).where(MachineModel.id == machine.id)
        )

    async def names(self, machine_ids: set[UUID]) -> dict[UUID, str]:
        if not machine_ids:
            return {}
        rows = await self._session.execute(
            select(MachineModel.id, MachineModel.name).where(MachineModel.id.in_(machine_ids))
        )
        return dict(rows.tuples().all())
