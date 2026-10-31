from __future__ import annotations

from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, literal_column, select, tuple_
from sqlalchemy.dialects.postgresql import insert

from src.app.domain.packages.advisories import (
    Assessment,
    Fix,
    InstalledPackage,
    PackageScanRepository,
    ReportedPackages,
    Scan,
    Triple,
    ecosystem_for,
)
from src.app.infrastructure.persistence.sqlalchemy.models.package_model import (
    OsvAdvisoryModel,
    PackageScanModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.playbook_model import PlaybookVersionModel
from src.app.infrastructure.persistence.sqlalchemy.models.run_model import VersionRunModel

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime
    from uuid import UUID

    from sqlalchemy import Result
    from sqlalchemy.ext.asyncio import AsyncSession


class SqlAlchemyPackageScanRepository(PackageScanRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def due(self, since: datetime, stale_before: datetime, limit: int) -> list[Triple]:
        element = func.jsonb_array_elements(VersionRunModel.packages).table_valued("value")
        rows: Result[tuple[str | None, str, str]] = await self._session.execute(
            select(
                VersionRunModel.os,
                literal_column("value->>0").label("name"),
                literal_column("value->>1").label("version"),
            )
            .select_from(VersionRunModel)
            .join(element, literal_column("true"))
            .where(VersionRunModel.reported_at >= since)
            .distinct()
        )
        reported = {
            Triple(ecosystem, name, version)
            for os, name, version in rows.tuples()
            if (ecosystem := ecosystem_for(os)) is not None
        }
        if not reported:
            return []
        fresh = await self._session.execute(
            select(PackageScanModel.ecosystem, PackageScanModel.name, PackageScanModel.version)
            .where(
                tuple_(
                    PackageScanModel.ecosystem, PackageScanModel.name, PackageScanModel.version
                ).in_([(t.ecosystem, t.name, t.version) for t in reported])
            )
            .where(PackageScanModel.scanned_at >= stale_before)
        )
        done = {Triple(*row) for row in fresh.tuples()}
        return sorted(reported - done, key=lambda t: (t.ecosystem, t.name, t.version))[:limit]

    async def advisories(self, ids: Sequence[str]) -> dict[str, tuple[str, dict[str, Any]]]:
        if not ids:
            return {}
        rows = await self._session.execute(
            select(OsvAdvisoryModel.id, OsvAdvisoryModel.modified, OsvAdvisoryModel.document).where(
                OsvAdvisoryModel.id.in_(ids)
            )
        )
        return {
            advisory_id: (modified, document) for advisory_id, modified, document in rows.tuples()
        }

    async def keep_advisory(
        self, advisory_id: str, modified: str, document: dict[str, Any]
    ) -> None:
        statement = insert(OsvAdvisoryModel).values(
            id=advisory_id, modified=modified, document=document
        )
        await self._session.execute(
            statement.on_conflict_do_update(
                index_elements=[OsvAdvisoryModel.id],
                set_={"modified": modified, "document": document, "fetched_at": func.now()},
            )
        )

    async def save(self, scan: Scan) -> None:
        fixable = [asdict(fix) for fix in scan.assessment.fixable]
        statement = insert(PackageScanModel).values(
            ecosystem=scan.triple.ecosystem,
            name=scan.triple.name,
            version=scan.triple.version,
            fixable=fixable,
            unfixed=scan.assessment.unfixed,
            scanned_at=scan.scanned_at,
        )
        await self._session.execute(
            statement.on_conflict_do_update(
                index_elements=[
                    PackageScanModel.ecosystem,
                    PackageScanModel.name,
                    PackageScanModel.version,
                ],
                set_={
                    "fixable": fixable,
                    "unfixed": scan.assessment.unfixed,
                    "scanned_at": scan.scanned_at,
                },
            )
        )

    async def reported(self, playbook_id: UUID, since: datetime) -> list[ReportedPackages]:
        latest = (
            select(VersionRunModel)
            .join(PlaybookVersionModel, PlaybookVersionModel.id == VersionRunModel.version_id)
            .where(
                PlaybookVersionModel.playbook_id == playbook_id,
                VersionRunModel.reported_at >= since,
                func.jsonb_array_length(VersionRunModel.packages) > 0,
            )
            .order_by(
                VersionRunModel.identity_key,
                VersionRunModel.reported_at.desc(),
                VersionRunModel.id.desc(),
            )
            .distinct(VersionRunModel.identity_key)
        )
        runs = (await self._session.execute(latest)).scalars().all()
        found = [
            ReportedPackages(
                key=run.identity_key,
                kind=run.identity_kind,
                reported_at=run.reported_at,
                os=run.os,
                packages=tuple(InstalledPackage(name, version) for name, version in run.packages),
            )
            for run in runs
        ]
        return sorted(found, key=lambda machine: machine.reported_at, reverse=True)

    async def scans(self, triples: Sequence[Triple]) -> dict[Triple, Scan]:
        if not triples:
            return {}
        rows = await self._session.execute(
            select(PackageScanModel).where(
                tuple_(
                    PackageScanModel.ecosystem, PackageScanModel.name, PackageScanModel.version
                ).in_([(t.ecosystem, t.name, t.version) for t in triples])
            )
        )
        return {
            (triple := Triple(row.ecosystem, row.name, row.version)): Scan(
                triple=triple,
                assessment=Assessment(
                    fixable=tuple(Fix(**fix) for fix in row.fixable), unfixed=row.unfixed
                ),
                scanned_at=row.scanned_at,
            )
            for row in rows.scalars()
        }
