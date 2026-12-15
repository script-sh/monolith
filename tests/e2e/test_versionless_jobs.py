"""Inspect and reboot jobs: no version, signed as v2, one at a time per machine
(`MACHINE_INSIGHT_PLAN` 2.2)."""

from __future__ import annotations

import hashlib
import uuid
from typing import TYPE_CHECKING, Any

import pytest
from dishka import Scope
from redis import Redis

from src.app.application.common.policies.access_policy import Principal
from src.app.application.machine_jobs.machine_tasks import DispatchMachineTask
from src.app.application.machine_jobs.use_cases import Dispatched, Target
from src.app.domain.machine_jobs.errors import AgentTooOldError
from src.app.domain.machine_jobs.job import JobKind
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.value_objects import Role, WorkspaceId
from tests.e2e.test_access_tokens import bearer, sql
from tests.e2e.test_fleet import team
from tests.e2e.test_machine_jobs import dispatch, finish, job, lapse, poll, ready_machine, reap
from tests.e2e.test_machines import machine_token
from tests.e2e.test_workspaces import team_playbook

if TYPE_CHECKING:
    import httpx
    from fastapi import FastAPI

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

HEARTBEAT = "/api/v1/agent/heartbeat"
TOP = {"inspection": "top_processes", "limit": 5}


def calm(endpoint: tuple[str, int]) -> None:
    cache = Redis(host=endpoint[0], port=endpoint[1])
    try:
        cache.flushall()
    finally:
        cache.close()


async def beat(
    client: httpx.AsyncClient,
    endpoint: tuple[str, int],
    machine: dict[str, Any],
    capabilities: list[str],
    boot: str,
) -> None:
    calm(endpoint)
    sent = await client.post(
        HEARTBEAT,
        headers=bearer(machine["credential"]),
        json={
            "protocol": 2,
            "heartbeat_seconds": 30,
            "boot_id": boot,
            "capabilities": capabilities,
        },
    )
    assert sent.status_code in {200, 204}, sent.text


async def task(
    app: FastAPI,
    migrated_url: str,
    workspace: str,
    kind: JobKind,
    params: dict[str, Any],
    machine: dict[str, Any],
) -> Dispatched:
    user = (await sql(migrated_url, "SELECT id FROM users ORDER BY id LIMIT 1"))[0][0]
    home = WorkspaceId(uuid.UUID(workspace))
    actor = Principal(UserId(int(str(user))), home, {home: Role.OWNER})
    async with app.state.dishka_container(scope=Scope.REQUEST) as scope:
        use = await scope.get(DispatchMachineTask)
        dispatched: Dispatched = await use.execute(
            actor, home, kind, params, Target.of([uuid.UUID(machine["machine_id"])], None)
        )
        return dispatched


async def claim(
    client: httpx.AsyncClient, endpoint: tuple[str, int], machine: dict[str, Any]
) -> httpx.Response:
    calm(endpoint)
    return await poll(client, machine["credential"])


async def test_an_old_agent_is_refused_and_a_claim_carries_the_params_the_signature_hashes(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    app: FastAPI,
    migrated_url: str,
    redis_endpoint: tuple[str, int],
) -> None:
    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")

    with pytest.raises(AgentTooOldError):
        await task(app, migrated_url, workspace, JobKind.INSPECT, TOP, machine)
    refused = await sql(migrated_url, "SELECT count(*) FROM jobs")
    await beat(client, redis_endpoint, machine, ["inspect", "reboot"], "boot-1")
    await task(app, migrated_url, workspace, JobKind.INSPECT, TOP, machine)
    await task(app, migrated_url, workspace, JobKind.INSPECT, TOP, machine)
    await task(
        app, migrated_url, workspace, JobKind.INSPECT, {"inspection": "listening_now"}, machine
    )
    states = await sql(
        migrated_url, "SELECT state, params FROM jobs WHERE kind = 'inspect' ORDER BY id"
    )
    claimed = (await claim(client, redis_endpoint, machine)).json()

    sent = claimed["job"]
    assert refused == [(0,)]
    assert [state for state, _ in states] == ["cancelled", "queued", "queued"]
    assert sent["kind"] == "inspect"
    assert sent["version_id"] is None and sent["playbook_id"] is None
    assert sent["params"] == '{"inspection":"top_processes","limit":5}'
    digest = hashlib.sha256(sent["params"].encode()).hexdigest()
    assert f"params_sha256={digest}" in claimed["job_signature"]
    assert "version= params_sha256" in claimed["job_signature"]


async def test_a_job_the_agent_can_no_longer_run_stays_queued_until_it_can(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    app: FastAPI,
    migrated_url: str,
    redis_endpoint: tuple[str, int],
) -> None:
    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    await beat(client, redis_endpoint, machine, ["inspect", "reboot"], "boot-1")
    await task(app, migrated_url, workspace, JobKind.REBOOT, {}, machine)

    await beat(client, redis_endpoint, machine, ["inspect"], "boot-1")
    downgraded = await claim(client, redis_endpoint, machine)
    queued = await sql(migrated_url, "SELECT state FROM jobs WHERE kind = 'reboot'")
    await beat(client, redis_endpoint, machine, ["inspect", "reboot"], "boot-1")
    restored = await claim(client, redis_endpoint, machine)

    assert downgraded.status_code == 204
    assert queued == [("queued",)]
    assert restored.json()["job"]["kind"] == "reboot"


async def test_a_result_belongs_to_an_inspection_and_is_bounded(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    app: FastAPI,
    migrated_url: str,
    redis_endpoint: tuple[str, int],
) -> None:
    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    await beat(client, redis_endpoint, machine, ["inspect", "reboot"], "boot-1")
    sent = await task(app, migrated_url, workspace, JobKind.INSPECT, TOP, machine)
    claimed = (await claim(client, redis_endpoint, machine)).json()
    credential = machine["credential"]

    too_big = await finish(client, credential, claimed, exit_code=0, result={"x": "a" * 262144})
    rebooting = await finish(client, credential, claimed, exit_code=0, rebooting=True)
    accepted = await finish(client, credential, claimed, exit_code=0, result={"rows": [1, 2]})
    finished = await job(client, owner, str(sent.jobs[0].id))
    kept = await sql(migrated_url, "SELECT length(result_hash) FROM jobs WHERE kind = 'inspect'")

    _, version = await team_playbook(client, owner, workspace, private=True)
    await dispatch(client, owner, version, machine_ids=[machine["machine_id"]])
    applying = (await claim(client, redis_endpoint, machine)).json()
    stray = await finish(client, credential, applying, exit_code=0, result={"rows": []})

    assert too_big.status_code == 422 and too_big.json()["error"]["code"] == "result_too_large"
    assert rebooting.status_code == 422 and rebooting.json()["error"]["code"] == "invalid_finish"
    assert accepted.status_code == 204
    assert finished["state"] == "finished" and finished["outcome"] == "ok"
    assert finished["has_result"] is True and finished["version_id"] is None
    assert kept == [(64,)]
    assert stray.status_code == 422 and stray.json()["error"]["code"] == "invalid_result"


async def test_a_reboot_holds_the_machine_until_a_new_boot_shows_or_ten_minutes_pass(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    app: FastAPI,
    migrated_url: str,
    redis_endpoint: tuple[str, int],
) -> None:
    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)
    web1 = await ready_machine(client, token["token"], "web-1")
    web2 = await ready_machine(client, token["token"], "web-2")
    for machine in (web1, web2):
        await beat(client, redis_endpoint, machine, ["inspect", "reboot"], "boot-1")
    first = await task(app, migrated_url, workspace, JobKind.REBOOT, {}, web1)
    second = await task(app, migrated_url, workspace, JobKind.REBOOT, {}, web2)
    claimed = (await claim(client, redis_endpoint, web1)).json()
    abandoned = (await claim(client, redis_endpoint, web2)).json()

    await finish(client, web1["credential"], claimed, exit_code=0, rebooting=True)
    await finish(client, web2["credential"], abandoned, exit_code=0, rebooting=True)
    waiting = await job(client, owner, str(first.jobs[0].id))
    await task(app, migrated_url, workspace, JobKind.INSPECT, TOP, web1)
    blocked = await claim(client, redis_endpoint, web1)
    await reap(app)
    still = await job(client, owner, str(first.jobs[0].id))
    await beat(client, redis_endpoint, web1, ["inspect", "reboot"], "boot-2")
    await reap(app)
    back = await job(client, owner, str(first.jobs[0].id))
    next_up = await claim(client, redis_endpoint, web1)
    await lapse(migrated_url, str(second.jobs[0].id))
    await reap(app)
    gave_up = await job(client, owner, str(second.jobs[0].id))

    assert waiting["state"] == "awaiting_reboot" and waiting["outcome"] is None
    assert waiting["finished_at"] is None
    assert blocked.status_code == 204
    assert still["state"] == "awaiting_reboot"
    assert back["state"] == "finished" and back["outcome"] == "ok"
    assert next_up.json()["job"]["kind"] == "inspect"
    assert gave_up["state"] == "finished" and gave_up["outcome"] == "failed"
    assert gave_up["error"] == "the machine did not come back"
