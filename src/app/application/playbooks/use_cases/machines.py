"""Which servers run a playbook, and how it went for each (`MACHINES_SPEC.md` M16, M17).

**View**, like run history: it shows the same addresses that list already does, grouped.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.application.jobs.scan_packages import REPORTS_WINDOW
from src.app.domain.packages.advisories import Triple
from src.app.domain.playbooks.errors.playbook_errors import PlaybookNotFoundError
from src.app.domain.playbooks.repositories.machine_activity_repository import AUDIT_RETENTION

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import Principal
    from src.app.domain.packages.advisories import (
        InstalledPackage,
        PackageScanRepository,
        ReportedPackages,
        Scan,
    )
    from src.app.domain.playbooks.repositories.machine_activity_repository import (
        Machine,
        MachineActivityRepository,
        TimelineEntry,
    )
    from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId


class _Viewing:
    def __init__(self, playbooks: PlaybookRepository, activity: MachineActivityRepository) -> None:
        self._playbooks = playbooks
        self._activity = activity

    async def _check(self, actor: Principal, playbook_id: PlaybookId) -> None:
        playbook = await self._playbooks.get(playbook_id)
        if playbook is None:
            raise PlaybookNotFoundError
        assert_can(actor, playbook.workspace_id, Permission.VIEW)


class ListMachines(_Viewing):
    async def execute(self, actor: Principal, playbook_id: PlaybookId) -> list[Machine]:
        await self._check(actor, playbook_id)
        return await self._activity.machines(playbook_id, datetime.now(UTC) - AUDIT_RETENTION)


class MachineTimeline(_Viewing):
    async def execute(
        self, actor: Principal, playbook_id: PlaybookId, key: str
    ) -> list[TimelineEntry]:
        await self._check(actor, playbook_id)
        return await self._activity.timeline(playbook_id, key, datetime.now(UTC) - AUDIT_RETENTION)


@dataclass(frozen=True, slots=True)
class MachineVulnerabilities:
    """VULNERABILITIES_SPEC V6: a machine's reported packages with their scans; a scan is None
    until the job has looked, which is not the same as clean."""

    reported: ReportedPackages
    scans: tuple[tuple[InstalledPackage, Scan | None], ...]


class ListVulnerabilities:
    def __init__(self, playbooks: PlaybookRepository, scans: PackageScanRepository) -> None:
        self._playbooks = playbooks
        self._scans = scans

    async def execute(
        self, actor: Principal, playbook_id: PlaybookId
    ) -> list[MachineVulnerabilities]:
        playbook = await self._playbooks.get(playbook_id)
        if playbook is None:
            raise PlaybookNotFoundError
        assert_can(actor, playbook.workspace_id, Permission.VIEW)
        return await vulnerabilities_of(self._scans, playbook_id)


async def vulnerabilities_of(
    scans_repository: PackageScanRepository, playbook_id: PlaybookId
) -> list[MachineVulnerabilities]:
    machines = await scans_repository.reported(
        playbook_id.value, datetime.now(UTC) - REPORTS_WINDOW
    )
    triples = [
        Triple(ecosystem, package.name, package.version)
        for machine in machines
        if (ecosystem := machine.ecosystem) is not None
        for package in machine.packages
    ]
    scans = await scans_repository.scans(triples)

    return [
        MachineVulnerabilities(
            reported=machine,
            scans=tuple(
                (
                    package,
                    None
                    if machine.ecosystem is None
                    else scans.get(Triple(machine.ecosystem, package.name, package.version)),
                )
                for package in machine.packages
            ),
        )
        for machine in machines
    ]
