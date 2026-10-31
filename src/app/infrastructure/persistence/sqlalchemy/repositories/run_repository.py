from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import delete, select

from src.app.domain.playbooks.repositories.run_repository import (
    RUNS_KEPT_PER_VERSION,
    RunRepository,
)
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.domain.playbooks.value_objects.run_report import RecordedRun, RunStatus
from src.app.infrastructure.persistence.sqlalchemy.models.playbook_model import (
    PlaybookVersionModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.run_model import VersionRunModel

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
    from src.app.domain.playbooks.value_objects.origin import Origin
    from src.app.domain.playbooks.value_objects.run_report import RunReport


class SqlAlchemyRunRepository(RunRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, report: RunReport, origin: Origin) -> None:
        self._session.add(
            VersionRunModel(
                version_id=report.version_id.value,
                status=report.status.value,
                step=report.step,
                total=report.total,
                exit_code=report.exit_code,
                seconds=report.seconds,
                os=report.os,
                client_ip=origin.address,
                drifted=list(report.drifted),
                unchecked=list(report.unchecked),
                packages=[[package.name, package.version] for package in report.packages],
                identity_kind=origin.kind.value,
                identity_key=origin.key,
                user_id=None if origin.user_id is None else origin.user_id.value,
                api_token_id=origin.api_token_id,
                machine_token_id=origin.machine_token_id,
            )
        )
        await self._session.flush()
        kept = (
            select(VersionRunModel.id)
            .where(VersionRunModel.version_id == report.version_id.value)
            .order_by(VersionRunModel.reported_at.desc(), VersionRunModel.id.desc())
            .limit(RUNS_KEPT_PER_VERSION)
        )
        await self._session.execute(
            delete(VersionRunModel).where(
                VersionRunModel.version_id == report.version_id.value,
                VersionRunModel.id.not_in(kept),
            )
        )

    async def for_playbook(self, playbook_id: PlaybookId, limit: int) -> list[RecordedRun]:
        rows = await self._session.execute(
            select(VersionRunModel, PlaybookVersionModel.version_number)
            .join(PlaybookVersionModel, PlaybookVersionModel.id == VersionRunModel.version_id)
            .where(PlaybookVersionModel.playbook_id == playbook_id.value)
            .order_by(VersionRunModel.reported_at.desc(), VersionRunModel.id.desc())
            .limit(limit)
        )
        return [
            RecordedRun(
                id=run.id,
                version_id=VersionId(run.version_id),
                version_number=number,
                status=RunStatus(run.status),
                step=run.step,
                total=run.total,
                exit_code=run.exit_code,
                seconds=run.seconds,
                os=run.os,
                client_ip=None if run.client_ip is None else str(run.client_ip),
                reported_at=run.reported_at,
                drifted=tuple(run.drifted),
                unchecked=tuple(run.unchecked),
            )
            for run, number in rows.tuples()
        ]
