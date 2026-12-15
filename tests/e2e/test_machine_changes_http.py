"""The change feed over HTTP and in the worker (`MACHINE_INSIGHT_PLAN` 9)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from redis import Redis

from tests.e2e.test_fleet import team
from tests.e2e.test_machine_jobs import dispatch, finish, poll, ready_machine
from tests.e2e.test_machine_recommendations_http import scan
from tests.e2e.test_machines import machine_token
from tests.e2e.test_workspaces import team_playbook

if TYPE_CHECKING:
    import httpx
    from fastapi import FastAPI

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration


def document(packages: dict[str, str], scanned_at: str, kernel: str = "6.1") -> dict[str, Any]:
    return {
        "schema": 1,
        "scanned_at": scanned_at,
        "duration_ms": 10,
        "sections": {
            "packages": {
                "packages": {name: {"version": version} for name, version in packages.items()},
            },
            "kernels": {"running": kernel, "installed": [kernel]},
        },
        "errors": {},
    }


async def test_a_rescan_lists_what_changed_once_and_the_first_scan_lists_nothing(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    app: FastAPI,
    redis_endpoint: tuple[str, int],
) -> None:
    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    base = f"/api/v1/machines/{machine['machine_id']}/changes"
    credential = machine["credential"]

    await scan(
        client, app, credential, document({"curl": "1"}, "2026-12-14T10:00:00Z"), redis_endpoint
    )
    first = await client.get(base, headers=owner)
    changed = document({"curl": "2", "git": "1"}, "2026-12-14T11:00:00Z", kernel="6.2")
    await scan(client, app, credential, changed, redis_endpoint)
    await scan(
        client, app, credential, changed | {"scanned_at": "2026-12-14T12:00:00Z"}, redis_endpoint
    )
    feed = await client.get(base, headers=owner)
    only_kernel = await client.get(f"{base}?kinds=kernel_changed", headers=owner)
    fleet = await client.get(f"/api/v1/workspaces/{workspace}/changes", headers=owner)
    calendar = await client.get(
        f"/api/v1/workspaces/{workspace}/changes/calendar?days=365", headers=owner
    )

    assert first.json()["items"] == []
    found = {(i["kind"], i["subject"]): i for i in feed.json()["items"]}
    assert set(found) == {
        ("package_installed", "git"),
        ("package_upgraded", "curl"),
        ("kernel_changed", "6.2"),
    }
    assert found["package_upgraded", "curl"]["before"] == {"version": "1"}
    assert found["package_upgraded", "curl"]["after"] == {"version": "2"}
    assert found["package_upgraded", "curl"]["attribution"] == "unmanaged"
    assert found["package_upgraded", "curl"]["since"].startswith("2026-12-14T10:00:00")
    assert [i["kind"] for i in only_kernel.json()["items"]] == ["kernel_changed"]
    assert len(fleet.json()["items"]) == 3
    assert calendar.json()["days"] == [{"day": "2026-12-14", "managed": 0, "unmanaged": 3}]


async def test_a_package_a_playbook_run_names_is_managed_with_its_job_and_version(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    app: FastAPI,
    redis_endpoint: tuple[str, int],
) -> None:
    owner, workspace = await team(client, mailbox)
    _, version = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    credential = machine["credential"]
    base = f"/api/v1/machines/{machine['machine_id']}/changes"
    earlier = datetime.now(UTC) - timedelta(hours=1)
    later = datetime.now(UTC) + timedelta(minutes=1)

    await scan(
        client, app, credential, document({"curl": "1"}, earlier.isoformat()), redis_endpoint
    )
    sent = await dispatch(client, owner, version, machine_ids=[machine["machine_id"]])
    Redis(host=redis_endpoint[0], port=redis_endpoint[1]).flushall()
    claimed = (await poll(client, credential)).json()
    await finish(client, credential, claimed, exit_code=0)
    after = document({"curl": "1", "nginx": "1.0", "libpcre": "8"}, later.isoformat())
    await scan(client, app, credential, after, redis_endpoint)
    feed = await client.get(base, headers=owner)

    found = {i["subject"]: i for i in feed.json()["items"]}
    assert found["nginx"]["attribution"] == "managed"
    assert found["nginx"]["job_id"] == sent.json()["jobs"][0]["id"]
    assert found["nginx"]["version_id"] == version
    assert found["nginx"]["approved_by"] is not None
    assert found["libpcre"]["attribution"] == "managed_indirect"
    assert found["libpcre"]["job_id"] == found["nginx"]["job_id"]
