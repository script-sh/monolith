"""Health of a machine and of the fleet (`MACHINE_INSIGHT_PLAN` 7.2)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.e2e.test_fleet import enrol, team
from tests.e2e.test_machine_recommendations_http import document, scan
from tests.e2e.test_machines import machine_token

if TYPE_CHECKING:
    import httpx
    from fastapi import FastAPI

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration


async def test_a_scanned_machine_loses_points_for_its_findings_and_the_fleet_and_history_follow(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    app: FastAPI,
    redis_endpoint: tuple[str, int],
) -> None:
    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)
    machine = await enrol(client, token["token"], "web-1")
    base = f"/api/v1/machines/{machine['machine_id']}"

    before = await client.get(f"{base}/health", headers=owner)
    await scan(client, app, machine["credential"], document(), redis_endpoint)
    after = await client.get(f"{base}/health", headers=owner)
    await client.post(
        f"{base}/recommendations/dismiss",
        headers=owner,
        json={"rule": "security_update", "subject": "curl"},
    )
    dismissed = await client.get(f"{base}/health", headers=owner)
    history = await client.get(f"{base}/health/history", headers=owner)
    fleet = await client.get(f"/api/v1/workspaces/{workspace}/health", headers=owner)

    assert before.json()["coverage"] < after.json()["coverage"]
    assert {d["check"] for d in after.json()["deductions"]} >= {"security_updates", "cleanup_items"}
    assert after.json()["categories"]["security"] == 97
    assert dismissed.json()["categories"]["security"] == 100
    assert len(history.json()["days"]) == 1
    assert fleet.json()["machines"] == 1
    assert fleet.json()["average"] == dismissed.json()["score"]
