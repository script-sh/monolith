"""Packages reported by machines, looked up in a vulnerability database (`VULNERABILITIES_SPEC.md`).
OSV itself is replaced: the job is what is under test, not a third party."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.app.application.common.ports.vulnerability_database import (
    AdvisoryRef,
    VulnerabilityDatabase,
    VulnerabilityDatabaseUnavailableError,
)
from src.app.application.jobs.scan_packages import ScanPackages, ScanReport
from src.app.infrastructure.persistence.sqlalchemy.repositories.package_scan_repository import (
    SqlAlchemyPackageScanRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.unit_of_work import SqlAlchemyUnitOfWork
from tests.e2e.test_access_tokens import sql
from tests.e2e.test_pull import PLAYBOOKS, publish, sign_in

if TYPE_CHECKING:
    from collections.abc import Sequence

    import httpx

    from src.app.domain.packages.advisories import Triple

pytestmark = pytest.mark.integration

REPORT = (
    "status=ok&step=1&total=1&exit=0&seconds=4&os=debian-12"
    "&packages=nginx=1.22.1-9,glibc=2.36-9%2Bdeb12u14"
)
FIXED: dict[str, Any] = {
    "id": "DEBIAN-CVE-2024-7347",
    "modified": "2026-10-01T00:00:00Z",
    "upstream": ["CVE-2024-7347"],
    "details": "nginx mp4 module over-read",
    "affected": [
        {
            "package": {"ecosystem": "Debian:12", "name": "nginx"},
            "ranges": [{"events": [{"introduced": "0"}, {"fixed": "1.22.1-9+deb12u1"}]}],
        }
    ],
}
UNFIXED: dict[str, Any] = {
    "id": "DEBIAN-CVE-2009-4487",
    "modified": "2026-01-01T00:00:00Z",
    "affected": [
        {
            "package": {"ecosystem": "Debian:12", "name": "nginx"},
            "ranges": [{"events": [{"introduced": "0"}]}],
        }
    ],
}


@pytest.fixture(autouse=True)
async def no_scans_yet(app: object, migrated_url: str) -> None:
    """Scans and advisories belong to no user, so the shared truncation does not reach them."""
    await sql(migrated_url, "TRUNCATE package_scans, osv_advisories")


class FakeOsv(VulnerabilityDatabase):
    def __init__(self, *, down: bool = False) -> None:
        self.down = down
        self.queried: list[Triple] = []
        self.fetched: list[str] = []

    async def affecting(self, triples: Sequence[Triple]) -> list[list[AdvisoryRef]]:
        if self.down:
            raise VulnerabilityDatabaseUnavailableError("down")
        self.queried += triples
        return [
            [AdvisoryRef(FIXED["id"], FIXED["modified"]), AdvisoryRef(UNFIXED["id"], "x")]
            if triple.name == "nginx"
            else []
            for triple in triples
        ]

    async def advisory(self, advisory_id: str) -> dict[str, Any]:
        self.fetched.append(advisory_id)
        return FIXED if advisory_id == FIXED["id"] else UNFIXED


async def scan(migrated_url: str, osv: FakeOsv, now: datetime | None = None) -> ScanReport:
    engine = create_async_engine(migrated_url)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            job = ScanPackages(
                SqlAlchemyPackageScanRepository(session), osv, SqlAlchemyUnitOfWork(session)
            )
            return await job.execute(now)
    finally:
        await engine.dispose()


async def test_a_reported_package_is_looked_up_once_and_shown_with_its_fix(
    client: httpx.AsyncClient, migrated_url: str
) -> None:
    headers = await sign_in(client)
    playbook_id, version_id = await publish(client, headers)
    assert (await client.post(f"/pull/{version_id}/runs?{REPORT}")).status_code == 204
    before = await client.get(f"{PLAYBOOKS}/{playbook_id}/vulnerabilities", headers=headers)
    osv = FakeOsv()

    first = await scan(migrated_url, osv)
    again = await scan(migrated_url, osv)
    later = await scan(migrated_url, osv, datetime.now(UTC) + timedelta(days=2))
    shown = await client.get(f"{PLAYBOOKS}/{playbook_id}/vulnerabilities", headers=headers)

    assert [p["checked_at"] for p in before.json()["items"][0]["packages"]] == [None, None]
    assert (first.scanned, again.scanned, later.scanned) == (2, 0, 2)
    assert sorted(osv.fetched) == ["DEBIAN-CVE-2009-4487", "DEBIAN-CVE-2024-7347"]
    (machine,) = shown.json()["items"]
    assert machine["ecosystem"] == "Debian:12"
    nginx, glibc = machine["packages"]
    assert (glibc["name"], glibc["version"], glibc["fixable"]) == ("glibc", "2.36-9+deb12u14", [])
    assert nginx["fixable"] == [
        {
            "advisory": "DEBIAN-CVE-2024-7347",
            "cve": "CVE-2024-7347",
            "summary": "nginx mp4 module over-read",
            "fixed": "1.22.1-9+deb12u1",
        }
    ]
    assert nginx["unfixed"] == 1


async def test_with_the_database_down_nothing_is_kept_and_the_next_run_tries_again(
    client: httpx.AsyncClient, migrated_url: str
) -> None:
    headers = await sign_in(client)
    _, version_id = await publish(client, headers)
    await client.post(f"/pull/{version_id}/runs?{REPORT}")

    down = await scan(migrated_url, FakeOsv(down=True))
    kept = await sql(migrated_url, "SELECT count(*) FROM package_scans")
    up = await scan(migrated_url, FakeOsv())

    assert (down.unavailable, kept, up.scanned) == (True, [(0,)], 2)


@pytest.mark.parametrize("packages", ["nginx", "nginx=1,nginx=2", "Nginx=1"])
async def test_a_malformed_package_list_is_refused(
    client: httpx.AsyncClient, packages: str
) -> None:
    headers = await sign_in(client)
    _, version_id = await publish(client, headers)

    refused = await client.post(
        f"/pull/{version_id}/runs?status=ok&step=1&total=1&exit=0&seconds=1&packages={packages}"
    )

    assert refused.status_code == 400


async def test_the_machines_tab_names_the_steps_a_check_found(
    client: httpx.AsyncClient,
) -> None:
    """DRIFT_SPEC D5 on the Machines tab: the latest run and the timeline carry the steps."""
    headers = await sign_in(client)
    playbook_id, version_id = await publish(client, headers)
    await client.post(
        f"/pull/{version_id}/runs?status=drift&step=1&total=1&exit=3&seconds=1&drifted=1"
    )

    (machine,) = (await client.get(f"{PLAYBOOKS}/{playbook_id}/machines", headers=headers)).json()[
        "items"
    ]
    timeline = await client.get(
        f"{PLAYBOOKS}/{playbook_id}/machines/timeline",
        headers=headers,
        params={"identity": machine["identity"]},
    )

    assert machine["last_run"]["drifted"] == [1]
    assert [entry["drifted"] for entry in timeline.json()["items"]] == [[1]]
