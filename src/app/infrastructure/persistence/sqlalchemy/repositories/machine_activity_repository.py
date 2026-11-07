from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import delete, func, select

from src.app.application.common.ports.pull_audit import PullAudit
from src.app.domain.playbooks.repositories.machine_activity_repository import (
    MAX_MACHINES,
    MAX_TIMELINE,
    LastPull,
    LastRun,
    Machine,
    MachineActivityRepository,
    TimelineEntry,
)
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.domain.playbooks.value_objects.origin import OriginKind
from src.app.domain.playbooks.value_objects.run_report import RunStatus
from src.app.infrastructure.persistence.sqlalchemy.models.api_token_model import ApiTokenModel
from src.app.infrastructure.persistence.sqlalchemy.models.fleet_model import MachineModel
from src.app.infrastructure.persistence.sqlalchemy.models.machine_model import (
    MachineTokenModel,
    PullEventModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.playbook_model import (
    PlaybookVersionModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.run_model import VersionRunModel
from src.app.infrastructure.persistence.sqlalchemy.models.user_model import UserModel

if TYPE_CHECKING:
    from collections.abc import Collection
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from src.app.domain.playbooks.repositories.machine_activity_repository import PullEvent
    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId


def _address(value: object) -> str | None:
    return None if value is None else str(value)


class SqlAlchemyPullAudit(PullAudit):
    """A session of its own per call, for the reason `SqlAlchemyPullCounter` gives."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def record(self, event: PullEvent) -> None:
        origin = event.origin
        async with self._session_factory.begin() as session:
            session.add(
                PullEventModel(
                    playbook_id=event.playbook_id.value,
                    version_id=event.version_id.value,
                    pulled_at=event.at,
                    kind=origin.kind.value,
                    identity_key=origin.key,
                    user_id=None if origin.user_id is None else origin.user_id.value,
                    api_token_id=origin.api_token_id,
                    machine_token_id=origin.machine_token_id,
                    client_ip=origin.address,
                    user_agent=event.user_agent,
                    cached=event.cached,
                )
            )


class SqlAlchemyMachineActivityRepository(MachineActivityRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def machines(
        self, playbook_id: PlaybookId, since: datetime, *, hosts_only: bool = False
    ) -> list[Machine]:
        pulls = await self._latest_pulls(playbook_id, since)
        runs = await self._latest_runs(playbook_id, since)
        counted = await self._session.execute(
            select(PullEventModel.identity_key, func.count())
            .where(
                PullEventModel.playbook_id == playbook_id.value,
                PullEventModel.pulled_at >= since,
            )
            .group_by(PullEventModel.identity_key)
        )
        counts = dict(counted.tuples().all())
        identities = {key: row for key, (row, _) in runs.items()} | {
            key: row for key, (row, _) in pulls.items()
        }
        if hosts_only:
            identities = {key: row for key, row in identities.items() if key.startswith("host:")}
        usernames = await self._names(
            UserModel.id, UserModel.username, {row["user_id"] for row in identities.values()}
        )
        token_names = await self._names(
            ApiTokenModel.id,
            ApiTokenModel.name,
            {row["api_token_id"] for row in identities.values()},
        )
        machine_names = await self._names(
            MachineTokenModel.id,
            MachineTokenModel.name,
            {row["machine_token_id"] for row in identities.values()},
        )
        host_names = await self._names(
            MachineModel.id,
            MachineModel.name,
            {UUID(key.removeprefix("host:")) for key in identities if key.startswith("host:")},
        )

        machines = []
        for key, row in identities.items():
            kind = OriginKind(row["kind"])
            pull = pulls.get(key)
            run = runs.get(key)
            machines.append(
                Machine(
                    key=key,
                    kind=kind,
                    address=_address(row["client_ip"]),
                    username=usernames.get(row["user_id"]),
                    token_name=(
                        host_names.get(UUID(key.removeprefix("host:")))
                        if key.startswith("host:")
                        else machine_names.get(row["machine_token_id"])
                        if kind is OriginKind.MACHINE
                        else token_names.get(row["api_token_id"])
                    ),
                    pulls=int(counts.get(key, 0)),
                    last_pull=None if pull is None else pull[1],
                    last_run=None if run is None else run[1],
                )
            )
        machines.sort(key=lambda machine: machine.last_seen_at, reverse=True)
        return machines[:MAX_MACHINES]

    async def _latest_pulls(
        self, playbook_id: PlaybookId, since: datetime
    ) -> dict[str, tuple[dict[str, Any], LastPull]]:
        rows = await self._session.execute(
            select(PullEventModel, PlaybookVersionModel.version_number)
            .join(PlaybookVersionModel, PlaybookVersionModel.id == PullEventModel.version_id)
            .where(
                PullEventModel.playbook_id == playbook_id.value, PullEventModel.pulled_at >= since
            )
            .order_by(
                PullEventModel.identity_key,
                PullEventModel.pulled_at.desc(),
                PullEventModel.id.desc(),
            )
            .distinct(PullEventModel.identity_key)
        )
        return {
            event.identity_key: (
                {
                    "kind": event.kind,
                    "client_ip": event.client_ip,
                    "user_id": event.user_id,
                    "api_token_id": event.api_token_id,
                    "machine_token_id": event.machine_token_id,
                },
                LastPull(
                    at=event.pulled_at,
                    version_id=VersionId(event.version_id),
                    version_number=number,
                ),
            )
            for event, number in rows.tuples()
        }

    async def _latest_runs(
        self, playbook_id: PlaybookId, since: datetime
    ) -> dict[str, tuple[dict[str, Any], LastRun]]:
        rows = await self._session.execute(
            select(VersionRunModel, PlaybookVersionModel.version_number)
            .join(PlaybookVersionModel, PlaybookVersionModel.id == VersionRunModel.version_id)
            .where(
                PlaybookVersionModel.playbook_id == playbook_id.value,
                VersionRunModel.reported_at >= since,
            )
            .order_by(
                VersionRunModel.identity_key,
                VersionRunModel.reported_at.desc(),
                VersionRunModel.id.desc(),
            )
            .distinct(VersionRunModel.identity_key)
        )
        return {
            run.identity_key: (
                {
                    "kind": run.identity_kind,
                    "client_ip": run.client_ip,
                    "user_id": run.user_id,
                    "api_token_id": run.api_token_id,
                    "machine_token_id": run.machine_token_id,
                },
                LastRun(
                    at=run.reported_at,
                    version_number=number,
                    status=RunStatus(run.status),
                    step=run.step,
                    total=run.total,
                    exit_code=run.exit_code,
                    os=run.os,
                    drifted=tuple(run.drifted),
                ),
            )
            for run, number in rows.tuples()
        }

    async def _names(
        self, id_column: Any, name_column: Any, ids: Collection[Any]
    ) -> dict[Any, str]:
        wanted = [identifier for identifier in ids if identifier is not None]
        if not wanted:
            return {}
        rows = await self._session.execute(
            select(id_column, name_column).where(id_column.in_(wanted))
        )
        return {identifier: name for identifier, name in rows.tuples() if name is not None}

    async def timeline(
        self, playbook_id: PlaybookId, key: str, since: datetime
    ) -> list[TimelineEntry]:
        pulls = await self._session.execute(
            select(PullEventModel, PlaybookVersionModel.version_number)
            .join(PlaybookVersionModel, PlaybookVersionModel.id == PullEventModel.version_id)
            .where(
                PullEventModel.playbook_id == playbook_id.value,
                PullEventModel.identity_key == key,
                PullEventModel.pulled_at >= since,
            )
            .order_by(PullEventModel.pulled_at.desc(), PullEventModel.id.desc())
            .limit(MAX_TIMELINE)
        )
        runs = await self._session.execute(
            select(VersionRunModel, PlaybookVersionModel.version_number)
            .join(PlaybookVersionModel, PlaybookVersionModel.id == VersionRunModel.version_id)
            .where(
                PlaybookVersionModel.playbook_id == playbook_id.value,
                VersionRunModel.identity_key == key,
                VersionRunModel.reported_at >= since,
            )
            .order_by(VersionRunModel.reported_at.desc(), VersionRunModel.id.desc())
            .limit(MAX_TIMELINE)
        )
        entries = [
            TimelineEntry(
                type="pull",
                at=event.pulled_at,
                version_id=VersionId(event.version_id),
                version_number=number,
                address=_address(event.client_ip),
                cached=event.cached,
                user_agent=event.user_agent,
            )
            for event, number in pulls.tuples()
        ] + [
            TimelineEntry(
                type="run",
                at=run.reported_at,
                version_id=VersionId(run.version_id),
                version_number=number,
                address=_address(run.client_ip),
                status=RunStatus(run.status),
                step=run.step,
                total=run.total,
                exit_code=run.exit_code,
                seconds=run.seconds,
                os=run.os,
                drifted=tuple(run.drifted),
            )
            for run, number in runs.tuples()
        ]
        entries.sort(key=lambda entry: entry.at, reverse=True)
        return entries[:MAX_TIMELINE]

    async def delete_pulls_before(self, cutoff: datetime, limit: int) -> int:
        doomed = (
            select(PullEventModel.id)
            .where(PullEventModel.pulled_at < cutoff)
            .order_by(PullEventModel.pulled_at)
            .limit(limit)
        )
        deleted = await self._session.execute(
            delete(PullEventModel)
            .where(PullEventModel.id.in_(doomed.scalar_subquery()))
            .returning(PullEventModel.id)
        )
        return len(deleted.scalars().all())
