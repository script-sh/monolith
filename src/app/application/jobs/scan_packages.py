"""`scan-packages` (`VULNERABILITIES_SPEC.md` V3): what machines reported, looked up in OSV."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

from src.app.application.common.ports.vulnerability_database import (
    VulnerabilityDatabaseUnavailableError,
)
from src.app.core.logging.logger import get_logger
from src.app.domain.packages.advisories import Scan, assess

if TYPE_CHECKING:
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.common.ports.vulnerability_database import VulnerabilityDatabase
    from src.app.domain.packages.advisories import PackageScanRepository

logger = get_logger(__name__)

REPORTS_WINDOW: Final = timedelta(days=30)
RESCAN_AFTER: Final = timedelta(days=1)
BATCH: Final = 500


@dataclass(frozen=True, slots=True)
class ScanReport:
    scanned: int
    advisories_fetched: int
    unavailable: bool


class ScanPackages:
    def __init__(
        self,
        scans: PackageScanRepository,
        database: VulnerabilityDatabase,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._scans = scans
        self._database = database
        self._unit_of_work = unit_of_work

    async def execute(self, now: datetime | None = None) -> ScanReport:
        """Fails soft: with OSV down nothing is written and the next run tries again."""
        moment = now or datetime.now(UTC)
        due = await self._scans.due(moment - REPORTS_WINDOW, moment - RESCAN_AFTER, BATCH)
        if not due:
            return ScanReport(scanned=0, advisories_fetched=0, unavailable=False)
        fetched = 0
        try:
            affecting = await self._database.affecting(due)
            wanted = {ref.id: ref.modified for refs in affecting for ref in refs}
            cached = await self._scans.advisories(list(wanted))
            documents = {
                advisory_id: document
                for advisory_id, (modified, document) in cached.items()
                if modified == wanted[advisory_id]
            }
            for advisory_id, modified in wanted.items():
                if advisory_id in documents:
                    continue
                document = await self._database.advisory(advisory_id)
                await self._scans.keep_advisory(advisory_id, modified, document)
                documents[advisory_id] = document
                fetched += 1
        except VulnerabilityDatabaseUnavailableError:
            logger.warning("OSV unavailable; %s package(s) left for the next run", len(due))
            await self._unit_of_work.rollback()
            return ScanReport(scanned=0, advisories_fetched=0, unavailable=True)

        for triple, refs in zip(due, affecting, strict=True):
            advisories = [documents[ref.id] for ref in refs]
            await self._scans.save(
                Scan(
                    triple=triple,
                    assessment=assess(advisories, triple.ecosystem, triple.name),
                    scanned_at=moment,
                )
            )
        await self._unit_of_work.commit()
        return ScanReport(scanned=len(due), advisories_fetched=fetched, unavailable=False)
