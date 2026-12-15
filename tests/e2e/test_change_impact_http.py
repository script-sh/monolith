"""Impact of a change, read by an operator: the verdict follows the metrics around it, other changes
are named, and the operator's selector bounds it (`MACHINE_INSIGHT_PLAN` 8.1)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from tests.e2e.test_access_tokens import sql
from tests.e2e.test_fleet import team
from tests.e2e.test_machine_jobs import ready_machine
from tests.e2e.test_machines import machine_token
from tests.e2e.test_operators import code, create, invoke

if TYPE_CHECKING:
    import httpx
    from fastapi import FastAPI

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

AT = "to_timestamp(floor(extract(epoch FROM now()) / 300) * 300) - interval '90 minutes'"


async def metrics_around(
    url: str, workspace: str, machine: dict[str, Any], before: float, after: float, buckets: int
) -> None:
    await sql(url, "SELECT machine_metrics_maintain(30)")
    for name, start, cpu in (
        ("before", f"({AT} - interval '70 minutes')", before),
        ("after", f"({AT})", after),
    ):
        assert name
        await sql(
            url,
            "INSERT INTO machine_metrics_5m (machine_id, workspace_id, bucket, samples, cpu_avg, "
            "mem_used_avg_mb, mem_total_mb, load1_avg) "
            f"SELECT '{machine['machine_id']}', '{workspace}', {start} + g * interval '5 minutes', "
            f"6, {cpu}, 500, 1000, 0.5 FROM generate_series(0, {buckets - 1}) AS g",
        )


async def changed(url: str, workspace: str, machine: dict[str, Any], *subjects: str) -> None:
    for subject in subjects:
        await sql(
            url,
            "INSERT INTO machine_changes (machine_id, workspace_id, at, since, inventory_hash, "
            "kind, subject, after, attribution) "
            f"SELECT '{machine['machine_id']}', '{workspace}', {AT}, {AT} - interval '10 minutes', "
            f"'h', 'package_installed', '{subject}', '{{\"version\": \"1\"}}'::jsonb, 'unmanaged'",
        )


async def change_id(url: str, machine: dict[str, Any], subject: str) -> int:
    rows = await sql(
        url,
        f"SELECT id FROM machine_changes WHERE machine_id = '{machine['machine_id']}' "
        f"AND subject = '{subject}'",
    )
    found: Any = rows[0][0]
    return int(found)


async def test_the_verdict_follows_the_metrics_and_names_the_other_changes_in_the_window(
    app: FastAPI,
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
) -> None:
    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)
    slow = await ready_machine(client, token["token"], "slow-1", "env=prod")
    steady = await ready_machine(client, token["token"], "steady-1", "env=prod")
    thin = await ready_machine(client, token["token"], "thin-1", "env=prod")
    await metrics_around(migrated_url, workspace, slow, 20, 80, 12)
    await metrics_around(migrated_url, workspace, steady, 20, 22, 12)
    await metrics_around(migrated_url, workspace, thin, 20, 80, 3)
    await changed(migrated_url, workspace, slow, "stress-ng", "curl")
    await changed(migrated_url, workspace, steady, "stress-ng")
    await changed(migrated_url, workspace, thin, "stress-ng")
    made = await create(client, owner, workspace, capabilities=["get_change_impact"])
    key = made["secret"]

    async def impact(machine: dict[str, Any], **extra: Any) -> Any:
        found = await invoke(
            app,
            key,
            "get_change_impact",
            {
                "machine_id": machine["machine_id"],
                "change_id": await change_id(migrated_url, machine, "stress-ng"),
                "window_hours": 1,
                **extra,
            },
        )
        assert found.ok, found.error
        return found.output

    worse = await impact(slow)
    flat = await impact(steady)
    short = await impact(thin)

    assert worse["verdict"] == "regressed" and worse["regressed_metrics"] == ["cpu"]
    assert worse["subject"] == "stress-ng" and worse["origin"] is None
    assert [item["subject"] for item in worse["confounders"]] == ["curl"]
    assert (
        worse["before"]["metrics"]["cpu"]["p95"] == 20
        and worse["after"]["metrics"]["cpu"]["p95"] == 80
    )
    assert flat["verdict"] == "no_clear_change" and flat["confounders"] == []
    assert short["verdict"] == "insufficient_data"


async def test_it_needs_exactly_one_anchor_stays_inside_the_selector_and_knows_no_foreign_change(
    app: FastAPI,
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
) -> None:
    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)
    prod = await ready_machine(client, token["token"], "web-prod", "env=prod")
    dev = await ready_machine(client, token["token"], "web-dev", "env=dev")
    await changed(migrated_url, workspace, prod, "stress-ng")
    await changed(migrated_url, workspace, dev, "stress-ng")
    made = await create(
        client, owner, workspace, selector="env=prod", capabilities=["get_change_impact"]
    )
    key = made["secret"]
    own = await change_id(migrated_url, prod, "stress-ng")
    foreign = await change_id(migrated_url, dev, "stress-ng")

    neither = await invoke(app, key, "get_change_impact", {"machine_id": prod["machine_id"]})
    both = await invoke(
        app,
        key,
        "get_change_impact",
        {"machine_id": prod["machine_id"], "change_id": own, "at": "2026-01-01T00:00:00Z"},
    )
    outside = await invoke(
        app, key, "get_change_impact", {"machine_id": dev["machine_id"], "change_id": foreign}
    )
    borrowed = await invoke(
        app, key, "get_change_impact", {"machine_id": prod["machine_id"], "change_id": foreign}
    )

    assert code(neither) == "invalid_input" and code(both) == "invalid_input"
    assert code(outside) == "out_of_scope"
    assert code(borrowed) == "not_found"
