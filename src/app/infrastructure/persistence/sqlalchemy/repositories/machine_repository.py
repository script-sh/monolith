from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import and_, func, or_, select, text

from src.app.domain.fleet.facts import merged_document
from src.app.domain.fleet.machine import (
    MACHINE_PLAYBOOKS_WINDOW,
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

_RUNS_PLAYBOOK: Final = (
    "(EXISTS (SELECT 1 FROM pull_events e WHERE e.identity_key = 'host:' || machines.id::text "
    "AND e.playbook_id = :playbook AND e.pulled_at > :since) "
    "OR EXISTS (SELECT 1 FROM jobs j WHERE j.machine_id = machines.id AND j.kind = 'apply' "
    "AND j.state = 'finished' AND j.playbook_id = :playbook AND j.created_at > :since "
    "AND j.finished_at > :since)) "
    "AND EXISTS (SELECT 1 FROM playbooks p WHERE p.id = :playbook "
    "AND p.workspace_id = machines.workspace_id AND p.deleted_at IS NULL)"
)


ONLINE_SECONDS: Final = int(ONLINE_WINDOW.total_seconds())


class MissingFactsBlobError(RuntimeError):
    pass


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
        agent_protocol=model.agent_protocol,
        heartbeat_seconds=model.heartbeat_seconds,
        agent_capabilities=tuple(model.agent_capabilities),
        boot_id=model.boot_id,
        boot_time=model.boot_time,
        metrics_at=model.metrics_at,
        cpu_now=model.cpu_now,
        mem_used_now_mb=model.mem_used_now_mb,
        mem_total_now_mb=model.mem_total_now_mb,
        disk_max_used_percent=model.disk_max_used_percent,
        inventory_requested_at=model.inventory_requested_at,
    )


class SqlAlchemyMachineRepository(MachineRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, machine: Machine) -> None:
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
        if query.playbook_id is not None:
            conditions.append(
                and_(
                    text(_RUNS_PLAYBOOK).bindparams(
                        playbook=query.playbook_id, since=now - MACHINE_PLAYBOOKS_WINDOW
                    )
                )
            )
        if query.status == "revoked":
            conditions.append(MachineModel.revoked_at.is_not(None))
        else:
            conditions.append(MachineModel.revoked_at.is_(None))
            heard_within = MachineModel.last_seen_at >= now - func.make_interval(
                0, 0, 0, 0, 0, 0, func.coalesce(MachineModel.heartbeat_seconds * 3, ONLINE_SECONDS)
            )
            if query.status == "online":
                conditions.append(heard_within)
            elif query.status == "offline":
                conditions.append(or_(MachineModel.last_seen_at.is_(None), ~heard_within))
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

    async def save(self, machine: Machine) -> None:
        model = await self._session.get(MachineModel, machine.id)
        if model is None:
            return
        model.name = machine.name
        model.labels = machine.labels
        model.last_seen_at = machine.last_seen_at
        model.last_address = machine.last_address
        model.agent_version = machine.agent_version
        model.facts_hash = machine.facts_hash
        model.facts_volatile = machine.facts_volatile
        model.facts_hostname = machine.facts_hostname
        model.facts_os_id = machine.facts_os_id
        model.facts_os_version_id = machine.facts_os_version_id
        model.facts_arch = machine.facts_arch
        model.facts_at = machine.facts_at
        model.revoked_at = machine.revoked_at
        model.agent_protocol = machine.agent_protocol
        model.heartbeat_seconds = machine.heartbeat_seconds
        model.agent_capabilities = list(machine.agent_capabilities)
        model.boot_id = machine.boot_id
        model.boot_time = machine.boot_time
        model.inventory_requested_at = machine.inventory_requested_at
        await self._session.flush()

    async def facts_of(self, machine: Machine) -> dict[str, Any] | None:
        if machine.facts_hash is None or machine.facts_volatile is None:
            return None
        stable = await self._session.scalar(
            select(BlobModel.data).where(BlobModel.hash == machine.facts_hash)
        )
        if stable is None:
            raise MissingFactsBlobError(machine.facts_hash)
        return merged_document(json.loads(stable), machine.facts_volatile)

    async def names(self, machine_ids: set[UUID]) -> dict[UUID, str]:
        if not machine_ids:
            return {}
        rows = await self._session.execute(
            select(MachineModel.id, MachineModel.name).where(MachineModel.id.in_(machine_ids))
        )
        return dict(rows.tuples().all())
