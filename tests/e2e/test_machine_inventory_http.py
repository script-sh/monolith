"""Machine inventories over HTTP and in the worker (`MACHINE_INSIGHT_PLAN` 4.2)."""

from __future__ import annotations

import gzip
import json
from typing import TYPE_CHECKING, Any

import pytest
from redis import Redis

from tests.e2e.conftest import run_queued
from tests.e2e.test_access_tokens import bearer, sql
from tests.e2e.test_fleet import HEARTBEAT, enrol, team
from tests.e2e.test_machines import machine_token
from tests.e2e.test_workspaces import WORKSPACES, invite_and_accept, verified

if TYPE_CHECKING:
    import httpx
    from fastapi import FastAPI

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

INVENTORY = "/api/v1/agent/inventory"
GZIP = {"Content-Encoding": "gzip", "Content-Type": "application/json"}


def document(
    *, python: list[dict[str, str]] | None = None, packages: dict[str, str] | None = None
) -> dict[str, Any]:
    return {
        "schema": 1,
        "scanned_at": "2026-12-14T10:00:00Z",
        "duration_ms": 900,
        "sections": {
            "packages": {
                "packages": {name: {"version": v} for name, v in (packages or {}).items()},
                "upgradable": [],
            },
            "python": {"items": python or []},
        },
        "errors": {},
    }


async def send(
    client: httpx.AsyncClient, credential: str, body: bytes, redis: tuple[str, int]
) -> httpx.Response:
    Redis(host=redis[0], port=redis[1]).flushall()
    return await client.post(
        INVENTORY, headers={**bearer(credential), **GZIP}, content=gzip.compress(body)
    )


def encoded(doc: dict[str, Any]) -> bytes:
    return json.dumps(doc).encode()


async def fleet_with_two(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> tuple[dict[str, str], str, dict[str, Any], dict[str, Any]]:
    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)
    first = await enrol(client, token["token"], "web-1")
    second = await enrol(client, token["token"], "web-2")
    return owner, workspace, first, second


async def test_two_virtualenvs_with_one_version_are_two_rows_and_a_rescan_touches_only_its_machine(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    app: FastAPI,
    redis_endpoint: tuple[str, int],
) -> None:
    owner, workspace, first, second = await fleet_with_two(client, mailbox)
    venvs = [
        {"name": "requests", "version": "2.31.0", "location": "/opt/a/.venv"},
        {"name": "requests", "version": "2.31.0", "location": "/opt/b/.venv"},
    ]

    one = await send(client, first["credential"], encoded(document(python=venvs)), redis_endpoint)
    other = await send(
        client,
        second["credential"],
        encoded(document(python=[{"name": "requests", "version": "2.19.0"}])),
        redis_endpoint,
    )
    await run_queued(app)
    rows = await sql(
        migrated_url,
        f"SELECT count(*) FROM machine_inventory_items WHERE machine_id = '{first['machine_id']}' "
        "AND name = 'requests'",
    )
    again = await send(
        client,
        first["credential"],
        encoded(document(python=[{"name": "requests", "version": "2.32.0"}])),
        redis_endpoint,
    )
    await run_queued(app)
    found = await client.get(
        f"{WORKSPACES}/{workspace}/fleet/search",
        headers=owner,
        params={"q": "request", "kind": "python"},
    )
    old = await client.get(
        f"{WORKSPACES}/{workspace}/fleet/search",
        headers=owner,
        params={"q": "requests", "version": "<2.20"},
    )

    assert (one.status_code, other.status_code, again.status_code) == (202, 202, 202)
    assert rows[0][0] == 2
    [group] = found.json()["items"]
    assert sorted((hit["machine_name"], hit["version"]) for hit in group["hits"]) == [
        ("web-1", "2.32.0"),
        ("web-2", "2.19.0"),
    ]
    assert [hit["machine_name"] for hit in old.json()["items"][0]["hits"]] == ["web-2"]


async def test_a_gzip_bomb_and_an_oversized_body_are_refused_and_nothing_is_stored(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    redis_endpoint: tuple[str, int],
) -> None:
    _, _, machine, _ = await fleet_with_two(client, mailbox)
    bomb = await send(
        client, machine["credential"], b'{"schema":1,"x":"' + b"0" * 9_000_000, redis_endpoint
    )
    Redis(host=redis_endpoint[0], port=redis_endpoint[1]).flushall()
    huge = await client.post(
        INVENTORY, headers=bearer(machine["credential"]), content=b"x" * (2 * 1024 * 1024 + 1)
    )
    stored = await sql(migrated_url, "SELECT count(*) FROM machine_inventories")

    assert bomb.status_code == 413 and huge.status_code == 413
    assert stored[0][0] == 0


@pytest.mark.parametrize(
    "mutate",
    [
        lambda doc: doc["sections"]["packages"]["packages"].update({"evil; rm -rf /": {}}),
        lambda doc: doc["sections"].update({"unknown": {}}),
        lambda doc: doc.update({"schema": 2}),
    ],
)
async def test_a_document_that_breaks_the_shape_is_refused_whole(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    redis_endpoint: tuple[str, int],
    mutate: Any,
) -> None:
    _, _, machine, _ = await fleet_with_two(client, mailbox)
    doc = document(packages={"nginx": "1.22"})
    mutate(doc)

    refused = await send(client, machine["credential"], encoded(doc), redis_endpoint)
    stored = await sql(migrated_url, "SELECT count(*) FROM machine_inventories")

    assert refused.status_code == 422, refused.text
    assert stored[0][0] == 0


async def test_a_requested_scan_is_announced_once_and_only_an_editor_may_ask(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    redis_endpoint: tuple[str, int],
) -> None:
    owner, workspace, machine, _ = await fleet_with_two(client, mailbox)
    viewer = await verified(client, mailbox, "viewer@example.com", "viewer")
    await invite_and_accept(
        client, mailbox, workspace, owner, viewer, email="viewer@example.com", role="viewer"
    )
    beat = {"protocol": 2, "heartbeat_seconds": 30}

    refused = await client.post(f"/api/v1/machines/{machine['machine_id']}/scan", headers=viewer)
    asked = await client.post(f"/api/v1/machines/{machine['machine_id']}/scan", headers=owner)
    Redis(host=redis_endpoint[0], port=redis_endpoint[1]).flushall()
    first = await client.post(HEARTBEAT, headers=bearer(machine["credential"]), json=beat)
    Redis(host=redis_endpoint[0], port=redis_endpoint[1]).flushall()
    second = await client.post(HEARTBEAT, headers=bearer(machine["credential"]), json=beat)

    assert (refused.status_code, asked.status_code) == (403, 202)
    assert first.json()["scan"] is True and second.json()["scan"] is False


async def test_the_inventory_is_read_by_section_and_a_machine_without_one_is_not_found(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    app: FastAPI,
    redis_endpoint: tuple[str, int],
) -> None:
    owner, _, machine, _ = await fleet_with_two(client, mailbox)
    url = f"/api/v1/machines/{machine['machine_id']}/inventory"

    before = await client.get(url, headers=owner)
    await send(
        client, machine["credential"], encoded(document(packages={"nginx": "1.22"})), redis_endpoint
    )
    whole = await client.get(url, headers=owner)
    only = await client.get(url, headers=owner, params={"section": "python"})

    assert before.status_code == 404
    assert set(whole.json()["sections"]) == {"packages", "python"}
    assert set(only.json()["sections"]) == {"python"}
    assert whole.json()["counts"]["packages"] == 1
