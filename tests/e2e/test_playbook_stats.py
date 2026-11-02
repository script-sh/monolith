"""`PLAYBOOK_STATS_SPEC.md` over HTTP, against rows written at chosen instants."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from tests.e2e.test_access_tokens import sql
from tests.e2e.test_pull import publish, sign_in

if TYPE_CHECKING:
    import httpx

pytestmark = pytest.mark.integration


async def pull_at(url: str, playbook: str, version: str, at: datetime, identity: str) -> None:
    await sql(
        url,
        "INSERT INTO pull_events (playbook_id, version_id, pulled_at, kind, identity_key, cached) "
        f"VALUES ('{playbook}', '{version}', '{at.isoformat()}', 'anonymous', '{identity}', false)",
    )


async def run_at(url: str, version: str, at: datetime, status: str, seconds: int) -> None:
    await sql(
        url,
        "INSERT INTO version_runs (version_id, status, step, total, exit_code, seconds, "
        "reported_at, identity_kind, identity_key) "
        f"VALUES ('{version}', '{status}', 1, 1, {0 if status != 'failed' else 1}, {seconds}, "
        f"'{at.isoformat()}', 'anonymous', 'addr:1')",
    )


def by_day(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {entry["day"]: entry for entry in body["days"]}


async def test_late_evening_utc_is_the_next_day_in_minsk_and_every_day_is_present(
    client: httpx.AsyncClient, migrated_url: str
) -> None:
    headers = await sign_in(client)
    playbook, version = await publish(client, headers)
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    late = today - timedelta(minutes=30)
    await pull_at(migrated_url, playbook, version, late, "addr:a")
    await run_at(migrated_url, version, late, "ok", 4)

    utc = (
        await client.get(f"/api/v1/playbooks/{playbook}/stats?days=7&tz=UTC", headers=headers)
    ).json()
    minsk = (
        await client.get(
            f"/api/v1/playbooks/{playbook}/stats?days=7&tz=Europe/Minsk", headers=headers
        )
    ).json()

    yesterday = (today - timedelta(days=1)).date().isoformat()
    assert len(utc["days"]) == 7
    assert by_day(utc)[yesterday]["fetches"] == 1
    assert by_day(utc)[yesterday]["runs"]["ok"] == 1
    assert by_day(minsk)[today.date().isoformat()]["fetches"] == 1
    assert by_day(minsk)[yesterday]["fetches"] == 0


async def test_identities_count_once_a_day_and_totals_split_at_the_window(
    client: httpx.AsyncClient, migrated_url: str
) -> None:
    headers = await sign_in(client)
    playbook, version = await publish(client, headers)
    noon = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0) - timedelta(days=1)
    for minute in range(3):
        await pull_at(migrated_url, playbook, version, noon + timedelta(minutes=minute), "addr:a")
    await pull_at(migrated_url, playbook, version, noon, "addr:b")
    await run_at(migrated_url, version, noon, "failed", 10)
    await run_at(migrated_url, version, noon, "clean", 2)
    before_window = noon - timedelta(days=7)
    await pull_at(migrated_url, playbook, version, before_window, "addr:c")

    body = (
        await client.get(f"/api/v1/playbooks/{playbook}/stats?days=7&tz=UTC", headers=headers)
    ).json()

    day = by_day(body)[noon.date().isoformat()]
    assert (day["fetches"], day["identities"]) == (4, 2)
    assert day["seconds_median"] == 6
    assert body["current"] == {"fetches": 4, "identities": 2, "runs": 2, "finished": 1}
    assert body["previous"]["fetches"] == 1


async def test_another_playbooks_runs_never_count_and_bad_input_is_refused(
    client: httpx.AsyncClient, migrated_url: str
) -> None:
    headers = await sign_in(client)
    playbook, _ = await publish(client, headers)
    _, other_version = await publish(client, headers)
    await run_at(migrated_url, other_version, datetime.now(UTC), "ok", 1)

    body = (await client.get(f"/api/v1/playbooks/{playbook}/stats", headers=headers)).json()
    unknown = await client.get(
        f"/api/v1/playbooks/{playbook}/stats?tz=Mars/Olympus", headers=headers
    )
    too_long = await client.get(f"/api/v1/playbooks/{playbook}/stats?days=91", headers=headers)
    stranger = await sign_in(client, email="stranger@example.com", username="stranger")
    outside = await client.get(f"/api/v1/playbooks/{playbook}/stats", headers=stranger)
    machines = await client.get(f"/api/v1/playbooks/{playbook}/machines", headers=stranger)

    assert body["current"]["runs"] == 0
    assert len(body["days"]) == 30
    assert (unknown.status_code, too_long.status_code) == (422, 422)
    assert outside.status_code == machines.status_code
