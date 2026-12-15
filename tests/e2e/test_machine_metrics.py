"""Machine metrics over HTTP (`MACHINE_INSIGHT_PLAN` 3.2): stored without ever failing a beat."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from src.app.infrastructure.persistence.sqlalchemy.repositories.machine_metrics_store import (
    SqlAlchemyMetricsStore,
)
from tests.e2e.test_access_tokens import bearer, sql
from tests.e2e.test_fleet import HEARTBEAT, enrol, team
from tests.e2e.test_machines import machine_token
from tests.e2e.test_workspaces import WORKSPACES, verified

if TYPE_CHECKING:
    import httpx

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration


def sample(**overrides: Any) -> dict[str, Any]:
    return {
        "interval_seconds": 30,
        "samples": 6,
        "cpu_percent_avg": 12.5,
        "cpu_percent_max": 40.0,
        "load1": 0.5,
        "memory_used_mb": 800,
        "memory_used_max_mb": 900,
        "memory_cached_mb": 300,
        "memory_total_mb": 2000,
        "disks": [{"mount": "/", "used_percent": 61.0, "inodes_used_percent": 4.0}],
        **overrides,
    }


async def machine(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> tuple[dict[str, str], str, dict[str, Any]]:
    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)
    return owner, workspace, await enrol(client, token["token"], "web-1")


async def raw_count(migrated_url: str, machine_id: str) -> int:
    rows = await sql(
        migrated_url, f"SELECT count(*) FROM machine_metrics WHERE machine_id = '{machine_id}'"
    )
    return int(str(rows[0][0]))


async def test_a_beat_with_an_impossible_sample_still_counts_the_machine_as_alive(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, _, enrolled = await machine(client, mailbox)

    beat = await client.post(
        HEARTBEAT,
        headers=bearer(enrolled["credential"]),
        json={"protocol": 2, "metrics": sample(cpu_percent_avg=101)},
    )
    detail = (await client.get(f"/api/v1/machines/{enrolled['machine_id']}", headers=owner)).json()

    assert beat.status_code == 200, beat.text
    assert detail["online"] is True and detail["metrics_now"] is None
    assert await raw_count(migrated_url, enrolled["machine_id"]) == 0


async def test_a_sample_is_stored_on_the_server_clock_and_summarised_for_the_list(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace, enrolled = await machine(client, mailbox)

    await client.post(
        HEARTBEAT,
        headers=bearer(enrolled["credential"]),
        json={"protocol": 2, "metrics": sample(), "boot_time": "1999-01-01T00:00:00Z"},
    )
    listed = (await client.get(f"{WORKSPACES}/{workspace}/machines", headers=owner)).json()

    now = listed["items"][0]["metrics_now"]
    assert now["cpu"] == 12.5 and now["memory_percent"] == 40.0 and now["disk_max_percent"] == 61.0
    assert abs(datetime.fromisoformat(now["at"]).timestamp() - datetime.now(UTC).timestamp()) < 60
    assert await raw_count(migrated_url, enrolled["machine_id"]) == 1


async def test_a_missing_day_partition_loses_the_sample_not_the_heartbeat(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, _, enrolled = await machine(client, mailbox)
    today = datetime.now(UTC).strftime("%Y%m%d")
    await sql(migrated_url, f"DROP TABLE IF EXISTS machine_metrics_{today}")

    beat = await client.post(
        HEARTBEAT,
        headers=bearer(enrolled["credential"]),
        json={"protocol": 2, "metrics": sample()},
    )
    detail = (await client.get(f"/api/v1/machines/{enrolled['machine_id']}", headers=owner)).json()
    await sql(migrated_url, "SELECT machine_metrics_maintain(30)")

    assert beat.status_code == 200, beat.text
    assert detail["online"] is True and detail["metrics_now"] is None


async def test_maintenance_creates_a_week_ahead_and_drops_raw_days_past_two(
    migrated_url: str,
) -> None:
    await sql(
        migrated_url,
        "CREATE TABLE IF NOT EXISTS machine_metrics_20200101 PARTITION OF machine_metrics "
        "FOR VALUES FROM ('2020-01-01 00:00+00') TO ('2020-01-02 00:00+00')",
    )

    await sql(migrated_url, "SELECT machine_metrics_maintain(30)")
    names = {
        row[0]
        for row in await sql(
            migrated_url,
            "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
            "JOIN pg_class p ON p.oid = i.inhparent WHERE p.relname = 'machine_metrics'",
        )
    }

    ahead = await sql(
        migrated_url, "SELECT to_char((now() AT TIME ZONE 'UTC')::date + 7, 'YYYYMMDD')"
    )
    assert f"machine_metrics_{ahead[0][0]}" in names
    assert "machine_metrics_20200101" not in names


async def insert_history(migrated_url: str, machine_id: str, workspace: str) -> None:
    await sql(migrated_url, "SELECT machine_metrics_maintain(30)")
    await sql(
        migrated_url,
        "INSERT INTO machine_metrics (machine_id, workspace_id, at, interval_seconds, cpu_avg, "
        "cpu_max, mem_used_mb, mem_total_mb, disks) "
        f"SELECT '{machine_id}', '{workspace}', t, 30, "
        "10 + (extract(epoch FROM t)::bigint % 7), 50, "
        '800, 2000, \'[{"mount": "/", "used_percent": 60}]\'::jsonb '
        "FROM generate_series(now() - interval '24 hours', now() - interval '1 minute', "
        "interval '30 seconds') t "
        "WHERE t NOT BETWEEN now() - interval '125 minutes' AND now() - interval '115 minutes'",
    )


async def test_a_day_of_samples_comes_back_in_at_most_720_points_with_a_gap_as_null(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace, enrolled = await machine(client, mailbox)
    await insert_history(migrated_url, enrolled["machine_id"], workspace)

    response = await client.get(
        f"/api/v1/machines/{enrolled['machine_id']}/metrics?range=24h&fields=cpu,disks",
        headers=owner,
    )

    body = response.json()
    points = body["points"]
    gaps = [point for point in points if point["values"] is None]
    assert response.status_code == 200, response.text
    assert len(points) <= 720 and body["step_seconds"] == 120
    assert 4 <= len(gaps) <= 6, f"a 10-minute hole is five 2-minute bins, got {len(gaps)}"
    assert set(points[-2]["values"]) == {"cpu_avg", "cpu_max"}
    assert body["disks"][0]["mount"] == "/" and body["disks"][0]["points"][-2]["values"] == {
        "used_percent": 60.0
    }


async def test_the_one_hour_series_is_raw_and_marks_a_missed_beat_with_a_null(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace, enrolled = await machine(client, mailbox)
    await sql(migrated_url, "SELECT machine_metrics_maintain(30)")
    await sql(
        migrated_url,
        "INSERT INTO machine_metrics (machine_id, workspace_id, at, interval_seconds, cpu_avg) "
        f"SELECT '{enrolled['machine_id']}', '{workspace}', "
        "now() - make_interval(secs => s), 30, 5 "
        "FROM unnest(ARRAY[1800, 1770, 1740, 900, 870]) s",
    )

    response = await client.get(
        f"/api/v1/machines/{enrolled['machine_id']}/metrics?range=1h&fields=cpu", headers=owner
    )

    shape = [point["values"] is None for point in response.json()["points"]]
    assert shape == [False, False, False, True, False, False]


async def test_rolling_the_same_window_up_twice_equals_once(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    _, workspace, enrolled = await machine(client, mailbox)
    await sql(migrated_url, "SELECT machine_metrics_maintain(30)")
    await sql(
        migrated_url,
        "INSERT INTO machine_metrics (machine_id, workspace_id, at, interval_seconds, cpu_avg, "
        "cpu_max, mem_used_mb, mem_total_mb, disks) "
        f"SELECT '{enrolled['machine_id']}', '{workspace}', now() - make_interval(secs => s), 30, "
        's / 100.0, 90, 500, 1000, \'[{"mount": "/", "used_percent": 40}]\'::jsonb '
        "FROM generate_series(400, 1500, 30) s",
    )
    engine = create_async_engine(migrated_url)
    try:
        async with AsyncSession(engine) as session:
            store = SqlAlchemyMetricsStore(session)
            now = datetime.now(UTC)
            await store.rollup(now)
            await session.commit()
            first = await sql(
                migrated_url,
                "SELECT bucket, samples, cpu_avg, disks_max FROM machine_metrics_5m ORDER BY 1",
            )
            await store.rollup(now)
            await session.commit()
    finally:
        await engine.dispose()
    second = await sql(
        migrated_url,
        "SELECT bucket, samples, cpu_avg, disks_max FROM machine_metrics_5m ORDER BY 1",
    )

    assert first and first == second
    assert first[0][3] == {"/": 40.0}


async def test_a_stranger_reads_no_metrics_of_another_workspace(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    _, _, enrolled = await machine(client, mailbox)
    stranger = await verified(client, mailbox, "stranger@example.com", "stranger")

    series = await client.get(
        f"/api/v1/machines/{enrolled['machine_id']}/metrics", headers=stranger
    )
    summary = await client.get(
        f"/api/v1/machines/{enrolled['machine_id']}/metrics/summary", headers=stranger
    )

    assert series.status_code in (403, 404) and summary.status_code in (403, 404)


async def test_sparklines_hold_48_points_and_leave_out_foreign_machines(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace, enrolled = await machine(client, mailbox)
    other = await verified(client, mailbox, "other@example.com", "other")
    foreign_workspace = (
        await client.post(WORKSPACES, headers=other, json={"name": "Other", "kind": "team"})
    ).json()["id"]
    foreign = await enrol(
        client,
        (await machine_token(client, other, foreign_workspace))["token"],
        "foreign-1",
    )
    await sql(migrated_url, "SELECT machine_metrics_maintain(30)")
    await sql(
        migrated_url,
        "INSERT INTO machine_metrics_5m (machine_id, workspace_id, bucket, samples, cpu_avg, "
        "mem_used_avg_mb, mem_total_mb) "
        f"SELECT '{enrolled['machine_id']}', '{workspace}', "
        "to_timestamp(floor(extract(epoch FROM now()) / 300) * 300) - interval '1 hour', "
        "6, 25, 500, 1000",
    )

    response = await client.get(
        "/api/v1/fleet/metrics/sparklines",
        params={
            "workspace_id": workspace,
            "machine_ids": [enrolled["machine_id"], foreign["machine_id"]],
            "metric": "cpu",
        },
        headers=owner,
    )

    series = response.json()["series"]
    assert response.status_code == 200, response.text
    assert list(series) == [enrolled["machine_id"]]
    assert len(series[enrolled["machine_id"]]) == 48
    assert [v for v in series[enrolled["machine_id"]] if v is not None] == [25.0]


async def test_availability_counts_buckets_per_day_and_leaves_unknown_days_null(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace, enrolled = await machine(client, mailbox)
    await sql(migrated_url, "SELECT machine_metrics_maintain(30)")
    await sql(
        migrated_url,
        "UPDATE machines SET enrolled_at = now() - interval '10 days' "
        f"WHERE id = '{enrolled['machine_id']}'",
    )
    await sql(
        migrated_url,
        "INSERT INTO machine_metrics_5m (machine_id, workspace_id, bucket, samples, cpu_avg, "
        "mem_used_avg_mb, mem_total_mb) "
        f"SELECT '{enrolled['machine_id']}', '{workspace}', "
        "(date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC') - interval '1 day' "
        "+ g * interval '5 minutes', 6, 10, 100, 1000 FROM generate_series(0, 143) AS g",
    )
    url = f"/api/v1/machines/{enrolled['machine_id']}/availability"

    found = await client.get(f"{url}?days=30", headers=owner)
    anonymous = await client.get(url)
    too_long = await client.get(f"{url}?days=31", headers=owner)

    assert found.status_code == 200, found.text
    days = found.json()["days"]
    assert len(days) == 30
    assert days[-2]["up_percent"] == 50.0
    assert days[0]["up_percent"] is None and days[-12]["up_percent"] is None
    assert days[-10]["up_percent"] == 0.0
    assert anonymous.status_code == 401 and too_long.status_code == 422


async def test_forecast_dates_a_filling_disk_and_leaves_a_flat_one_without_a_date(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace, enrolled = await machine(client, mailbox)
    await sql(migrated_url, "SELECT machine_metrics_maintain(30)")
    await sql(
        migrated_url,
        "INSERT INTO machine_metrics_5m (machine_id, workspace_id, bucket, samples, cpu_avg, "
        "mem_used_avg_mb, mem_total_mb, disks_max) "
        f"SELECT '{enrolled['machine_id']}', '{workspace}', "
        "to_timestamp(floor(extract(epoch FROM now()) / 3600) * 3600) - g * interval '1 hour', "
        "12, 10, 100, 1000, "
        "jsonb_build_object('/', 60 - g * 0.1, '/data', 20.0) "
        "FROM generate_series(0, 95) AS g",
    )
    url = f"/api/v1/machines/{enrolled['machine_id']}/forecast"

    found = await client.get(url, headers=owner)
    anonymous = await client.get(url)

    assert found.status_code == 200, found.text
    disks = {item["mount"]: item for item in found.json()["disks"]}
    assert disks["/"]["outlook"] == "filling"
    assert 10 < disks["/"]["days_until_full"] < 20 and disks["/"]["full_at"] is not None
    assert disks["/data"]["outlook"] == "steady" and disks["/data"]["full_at"] is None
    assert anonymous.status_code == 401
