"""Hygiene recommendations over HTTP and in the worker (`MACHINE_INSIGHT_PLAN` 6.3)."""

from __future__ import annotations

import gzip
import json
from typing import TYPE_CHECKING, Any

import pytest
from redis import Redis

from tests.e2e.conftest import run_queued
from tests.e2e.test_access_tokens import bearer
from tests.e2e.test_fleet import enrol, team
from tests.e2e.test_machines import machine_token
from tests.e2e.test_workspaces import WORKSPACES, invite_and_accept, verified

if TYPE_CHECKING:
    import httpx
    from fastapi import FastAPI

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

INVENTORY = "/api/v1/agent/inventory"


def document(candidate: str = "8.0") -> dict[str, Any]:
    return {
        "schema": 1,
        "scanned_at": "2026-12-14T10:00:00Z",
        "duration_ms": 10,
        "sections": {
            "packages": {
                "packages": {
                    "curl": {"version": "7.0"},
                    "spare": {"version": "1", "size_kb": 4096},
                },
                "upgradable": [
                    {"name": "curl", "current": "7.0", "candidate": candidate, "security": True}
                ],
                "autoremovable": ["spare"],
                "residual_configs": ["oldpkg"],
            }
        },
        "errors": {},
    }


async def scan(
    client: httpx.AsyncClient,
    app: FastAPI,
    credential: str,
    doc: dict[str, Any],
    redis: tuple[str, int],
) -> None:
    Redis(host=redis[0], port=redis[1]).flushall()
    sent = await client.post(
        INVENTORY,
        headers={**bearer(credential), "Content-Encoding": "gzip"},
        content=gzip.compress(json.dumps(doc).encode()),
    )
    assert sent.status_code == 202
    await run_queued(app)


async def test_a_dismissal_holds_until_the_evidence_changes_and_a_viewer_cannot_make_one(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    app: FastAPI,
    redis_endpoint: tuple[str, int],
) -> None:
    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)
    machine = await enrol(client, token["token"], "web-1")
    base = f"/api/v1/machines/{machine['machine_id']}/recommendations"
    viewer = await verified(client, mailbox, "viewer@example.com", "viewer")
    await invite_and_accept(
        client, mailbox, workspace, owner, viewer, email="viewer@example.com", role="viewer"
    )
    await scan(client, app, machine["credential"], document(), redis_endpoint)

    listed = await client.get(base, headers=owner)
    refused = await client.post(
        f"{base}/dismiss", headers=viewer, json={"rule": "security_update", "subject": "curl"}
    )
    dismissed = await client.post(
        f"{base}/dismiss",
        headers=owner,
        json={"rule": "security_update", "subject": "curl", "reason": "held back"},
    )
    quiet = await client.get(base, headers=owner)
    await scan(client, app, machine["credential"], document(), redis_endpoint)
    still_quiet = await client.get(base, headers=owner)
    await scan(client, app, machine["credential"], document("9.0"), redis_endpoint)
    back = await client.get(base, headers=owner)

    assert {(i["rule"], i["subject"]) for i in listed.json()["items"]} == {
        ("security_update", "curl"),
        ("autoremove", "spare"),
        ("residual_config", "oldpkg"),
    }
    assert listed.json()["saves_mb"] == 4
    assert refused.status_code == 403
    assert dismissed.status_code == 204
    assert "security_update" not in {i["rule"] for i in quiet.json()["items"]}
    assert "security_update" not in {i["rule"] for i in still_quiet.json()["items"]}
    assert "security_update" in {i["rule"] for i in back.json()["items"]}


async def test_a_draft_carries_the_steps_of_the_chosen_findings_and_refuses_advice(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    app: FastAPI,
    redis_endpoint: tuple[str, int],
) -> None:
    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)
    machine = await enrol(client, token["token"], "web-1")
    base = f"/api/v1/machines/{machine['machine_id']}/recommendations"
    doc = document()
    doc["sections"]["reboot_required"] = {"required": True, "packages": []}
    await scan(client, app, machine["credential"], doc, redis_endpoint)

    drafted = await client.post(
        f"{base}/draft",
        headers=owner,
        json={
            "items": [
                {"rule": "security_update", "subject": "curl"},
                {"rule": "residual_config", "subject": "oldpkg"},
            ]
        },
    )
    advice = await client.post(
        f"{base}/draft",
        headers=owner,
        json={"items": [{"rule": "reboot_pending", "subject": "reboot"}]},
    )
    summary = await client.get(f"{WORKSPACES}/{workspace}/recommendations/summary", headers=owner)

    assert drafted.status_code == 200
    assert drafted.json()["targets"] == ["debian"]
    assert [step["payload"] for step in drafted.json()["steps"]] == [
        {"module": "package", "name": "curl", "state": "latest"},
        {"module": "package", "name": "oldpkg", "state": "purged"},
    ]
    assert advice.status_code == 422
    assert advice.json()["error"]["code"] == "recommendation_without_step"
    assert {r["rule"]: r["machines"] for r in summary.json()["rules"]}["autoremove"] == 1
