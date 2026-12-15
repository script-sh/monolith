from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from dishka import Scope
from redis import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.application.common.ports.blob_store import BlobSweep
from src.app.application.common.ports.event_bus import EventBus, Signal
from src.app.application.common.ports.unit_of_work import UnitOfWork
from src.app.application.machine_jobs.use_cases import JobPollThrottle, NextJob, ReapJobs
from src.app.domain.fleet.machine import MachineRepository
from src.app.domain.machine_jobs.job import JobRepository
from src.app.domain.workspaces.machine_tokens import MachineTokenRepository
from tests.e2e.test_access_tokens import bearer, sql
from tests.e2e.test_fleet import enrol, team
from tests.e2e.test_machines import machine_token
from tests.e2e.test_workspaces import WORKSPACES, invite_and_accept, team_playbook, verified

if TYPE_CHECKING:
    from collections.abc import Collection

    import httpx
    from fastapi import FastAPI

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

NEXT = "/api/v1/agent/jobs/next"


@pytest.fixture
def forget_polls(redis_endpoint: tuple[str, int]) -> Any:
    def forget() -> None:
        host, port = redis_endpoint
        cache = Redis(host=host, port=port)
        try:
            for key in cache.scan_iter("*jobs:poll*"):
                cache.delete(key)
        finally:
            cache.close()

    return forget


async def dispatch(
    client: httpx.AsyncClient, headers: dict[str, str], version: str, **body: Any
) -> httpx.Response:
    return await client.post(
        f"/api/v1/versions/{version}/jobs", headers=headers, json={"kind": "apply", **body}
    )


async def poll(client: httpx.AsyncClient, credential: str, wait: int = 0) -> httpx.Response:
    return await client.get(f"{NEXT}?wait={wait}", headers=bearer(credential))


async def job(client: httpx.AsyncClient, headers: dict[str, str], job_id: str) -> dict[str, Any]:
    found = await client.get(f"/api/v1/jobs/{job_id}", headers=headers)
    assert found.status_code == 200, found.text
    body: dict[str, Any] = found.json()
    return body


async def ready_machine(
    client: httpx.AsyncClient, token: str, name: str, *labels: str
) -> dict[str, Any]:
    machine = await enrol(client, token, name, *labels)
    assert (await poll(client, machine["credential"])).status_code == 204
    return machine


async def finish(
    client: httpx.AsyncClient, credential: str, claimed: dict[str, Any], **body: Any
) -> httpx.Response:
    return await client.post(
        f"/api/v1/agent/jobs/{claimed['job']['id']}/finish",
        headers=bearer(credential),
        json={"lease": claimed["lease"], **body},
    )


async def reap(app: FastAPI) -> None:
    async with app.state.dishka_container(scope=Scope.REQUEST) as scope:
        await (await scope.get(ReapJobs)).execute()


async def lapse(migrated_url: str, job_id: str) -> None:
    await sql(
        migrated_url,
        f"UPDATE jobs SET lease_until = now() - interval '1 second' WHERE id = '{job_id}'",
    )


async def test_a_selector_is_expanded_once_and_skips_what_cannot_take_the_job(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str, forget_polls: Any
) -> None:
    owner, workspace = await team(client, mailbox)
    playbook, version = await team_playbook(client, owner, workspace, private=True)
    other, _ = await team_playbook(client, owner, workspace, private=True)
    everything = await machine_token(client, owner, workspace)
    elsewhere = await machine_token(client, owner, workspace, name="b", playbook_ids=[other])
    taker = await ready_machine(client, everything["token"], "web-1", "role=web")
    await ready_machine(client, elsewhere["token"], "web-2", "role=web")
    await enrol(client, everything["token"], "web-3", "role=web")

    dispatched = await dispatch(client, owner, version, selector="role=web")
    late = await ready_machine(client, everything["token"], "web-4", "role=web")
    forget_polls()
    unknown = await dispatch(
        client, owner, version, machine_ids=[taker["machine_id"], late["machine_id"], playbook]
    )
    counted = await sql(migrated_url, "SELECT count(*) FROM jobs")

    assert dispatched.status_code == 201, dispatched.text
    body = dispatched.json()
    assert [item["machine_name"] for item in body["jobs"]] == ["web-1"]
    assert {(item["machine_name"], item["reason"]) for item in body["skipped"]} == {
        ("web-2", "out_of_scope"),
        ("web-3", "no_job_channel"),
    }
    assert (await poll(client, late["credential"])).status_code == 204
    assert unknown.status_code == 422
    assert counted == [(1,)]


async def test_a_check_of_a_script_older_than_drift_checks_is_refused(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    _, version = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    await sql(
        migrated_url,
        f"UPDATE compiled_scripts SET compiler_version = 5 WHERE version_id = '{version}'",
    )

    refused = await dispatch(
        client, owner, version, kind="check", machine_ids=[machine["machine_id"]]
    )

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "check_unsupported"


async def test_supersede_stays_within_its_kind_and_a_machine_runs_one_job_at_a_time(
    client: httpx.AsyncClient, mailbox: Mailbox, forget_polls: Any
) -> None:
    owner, workspace = await team(client, mailbox)
    _, version = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    target = {"machine_ids": [machine["machine_id"]]}

    first = (await dispatch(client, owner, version, **target)).json()["jobs"][0]["id"]
    forget_polls()
    claimed = (await poll(client, machine["credential"])).json()
    second = (await dispatch(client, owner, version, **target)).json()["jobs"][0]["id"]
    third = (await dispatch(client, owner, version, **target)).json()["jobs"][0]["id"]
    check = (await dispatch(client, owner, version, kind="check", **target)).json()
    forget_polls()
    while_running = await poll(client, machine["credential"])
    await finish(client, machine["credential"], claimed, exit_code=0)
    forget_polls()
    after = (await poll(client, machine["credential"])).json()

    assert claimed["job"]["id"] == first
    assert (await job(client, owner, first))["state"] == "finished"
    superseded = await job(client, owner, second)
    assert (superseded["state"], superseded["error"]) == ("cancelled", "superseded")
    assert (await job(client, owner, check["jobs"][0]["id"]))["state"] == "queued"
    assert while_running.status_code == 204
    assert after["job"]["id"] == third


async def test_two_dispatches_at_once_leave_one_queued_job_and_two_claims_take_one(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    _, version = await team_playbook(client, owner, workspace, private=True)
    _, other_version = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    target = {"machine_ids": [machine["machine_id"]]}

    answers = await asyncio.gather(
        dispatch(client, owner, version, **target), dispatch(client, owner, version, **target)
    )
    await dispatch(client, owner, other_version, **target)
    queued = await sql(
        migrated_url,
        "SELECT count(*) FROM jobs j JOIN playbook_versions v ON v.id = j.version_id "
        f"WHERE j.state = 'queued' AND j.version_id = '{version}'",
    )

    async def claim() -> object:
        async with app.state.dishka_container(scope=Scope.REQUEST) as scope:
            claimed = await (await scope.get(JobRepository)).claim(machine["machine_id"], ())
            await (await scope.get(UnitOfWork)).commit()
            return claimed

    claims = await asyncio.gather(claim(), claim())

    assert [answer.status_code for answer in answers] == [201, 201]
    assert queued == [(1,)]
    assert sum(found is not None for found in claims) == 1


async def test_a_cancel_racing_a_claim_has_exactly_one_winner(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, workspace = await team(client, mailbox)
    _, version = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    queued = (await dispatch(client, owner, version, machine_ids=[machine["machine_id"]])).json()
    job_id = queued["jobs"][0]["id"]

    async def in_scope(action: str) -> object:
        async with app.state.dishka_container(scope=Scope.REQUEST) as scope:
            jobs = await scope.get(JobRepository)
            outcome = (
                await jobs.claim(machine["machine_id"], ())
                if action == "claim"
                else await jobs.cancel(job_id, None)
            )
            await (await scope.get(UnitOfWork)).commit()
            return outcome

    claimed, cancelled = await asyncio.gather(in_scope("claim"), in_scope("cancel"))
    state = (await job(client, owner, job_id))["state"]

    assert (claimed is not None) != bool(cancelled)
    assert state == ("running" if claimed is not None else "cancelled")


async def test_an_expired_job_is_never_claimed(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str, forget_polls: Any
) -> None:
    owner, workspace = await team(client, mailbox)
    _, version = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    await dispatch(client, owner, version, machine_ids=[machine["machine_id"]])
    await sql(migrated_url, "UPDATE jobs SET expires_at = now() - interval '1 second'")
    forget_polls()

    assert (await poll(client, machine["credential"])).status_code == 204


class WatchingBus(EventBus):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self.in_transaction_while_waiting: bool | None = None

    async def publish(self, signal: Signal, key: str | None = None) -> None:
        return None

    async def wait(
        self, signals: Collection[Signal], timeout: float, key: str | None = None
    ) -> bool:
        self.in_transaction_while_waiting = self._session.in_transaction()
        await asyncio.sleep(timeout)
        return False


async def test_a_long_poll_holds_no_connection_and_finds_its_job_without_a_signal(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, forget_polls: Any
) -> None:
    owner, workspace = await team(client, mailbox)
    _, version = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    forget_polls()

    async with app.state.dishka_container(scope=Scope.REQUEST) as scope:
        session = await scope.get(AsyncSession)
        bus = WatchingBus(session)
        take = NextJob(
            await scope.get(MachineRepository),
            await scope.get(MachineTokenRepository),
            await scope.get(JobRepository),
            await scope.get(JobPollThrottle),
            bus,
            await scope.get(UnitOfWork),
        )
        waiting = asyncio.create_task(take.execute(machine["credential"], 2))
        await asyncio.sleep(0.5)
        dispatched = await dispatch(client, owner, version, machine_ids=[machine["machine_id"]])
        claimed = await waiting

    assert bus.in_transaction_while_waiting is False
    assert claimed is not None
    assert str(claimed.id) == dispatched.json()["jobs"][0]["id"]


async def test_a_long_poll_whose_agent_hung_up_claims_nothing(
    app: FastAPI,
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    forget_polls: Any,
) -> None:
    """The job lands while the poll waits; the agent is gone by the wake, so a claim would lease
    the job to a dead connection until the lease lapsed."""
    owner, workspace = await team(client, mailbox)
    _, version = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    forget_polls()

    async def hung_up() -> bool:
        return True

    async with app.state.dishka_container(scope=Scope.REQUEST) as scope:
        take = NextJob(
            await scope.get(MachineRepository),
            await scope.get(MachineTokenRepository),
            await scope.get(JobRepository),
            await scope.get(JobPollThrottle),
            WatchingBus(await scope.get(AsyncSession)),
            await scope.get(UnitOfWork),
        )
        waiting = asyncio.create_task(take.execute(machine["credential"], 1, hung_up))
        await asyncio.sleep(0.3)
        dispatched = await dispatch(client, owner, version, machine_ids=[machine["machine_id"]])
        claimed = await waiting
    state = await sql(
        migrated_url, f"SELECT state FROM jobs WHERE id = '{dispatched.json()['jobs'][0]['id']}'"
    )

    assert claimed is None
    assert state == [("queued",)]


async def test_a_lapsed_lease_requeues_once_and_then_fails(
    app: FastAPI,
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    forget_polls: Any,
) -> None:
    owner, workspace = await team(client, mailbox)
    _, version = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    job_id = (await dispatch(client, owner, version, machine_ids=[machine["machine_id"]])).json()[
        "jobs"
    ][0]["id"]
    forget_polls()
    first = (await poll(client, machine["credential"])).json()
    await client.post(
        f"/api/v1/agent/jobs/{job_id}/progress",
        headers=bearer(machine["credential"]),
        json={"lease": first["lease"], "steps": [{"index": 1, "status": "changed", "seconds": 2}]},
    )
    await lapse(migrated_url, job_id)
    await reap(app)
    forget_polls()
    second = (await poll(client, machine["credential"])).json()
    stale = await finish(client, machine["credential"], first, exit_code=0)
    again = await client.post(
        f"/api/v1/agent/jobs/{job_id}/progress",
        headers=bearer(machine["credential"]),
        json={"lease": second["lease"], "steps": [{"index": 1, "status": "ok", "seconds": 0}]},
    )
    reported = await job(client, owner, job_id)
    await lapse(migrated_url, job_id)
    await reap(app)
    failed = await job(client, owner, job_id)

    assert second["job"]["id"] == job_id
    assert stale.status_code == 409
    assert again.status_code == 204
    assert reported["attempt"] == 2
    assert reported["steps"] == [{"index": 1, "status": "ok", "seconds": 0}]
    assert (failed["state"], failed["outcome"]) == ("finished", "failed")
    assert failed["error"] == "the machine stopped reporting"


async def test_a_lapsed_job_with_a_successor_is_superseded_and_the_pass_goes_on(
    app: FastAPI,
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    forget_polls: Any,
) -> None:
    owner, workspace = await team(client, mailbox)
    _, version = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    busy = await ready_machine(client, token["token"], "web-1")
    idle = await ready_machine(client, token["token"], "web-2")
    running_id = (await dispatch(client, owner, version, machine_ids=[busy["machine_id"]])).json()[
        "jobs"
    ][0]["id"]
    forget_polls()
    await poll(client, busy["credential"])
    await dispatch(client, owner, version, machine_ids=[busy["machine_id"]])
    expiring = (await dispatch(client, owner, version, machine_ids=[idle["machine_id"]])).json()[
        "jobs"
    ][0]["id"]
    await lapse(migrated_url, running_id)
    await sql(
        migrated_url,
        f"UPDATE jobs SET expires_at = now() - interval '1 second' WHERE id = '{expiring}'",
    )

    await reap(app)
    superseded = await job(client, owner, running_id)

    assert (superseded["state"], superseded["error"]) == ("finished", "superseded")
    assert (await job(client, owner, expiring))["state"] == "expired"


async def test_the_server_decides_the_outcome_and_drops_impossible_steps(
    client: httpx.AsyncClient, mailbox: Mailbox, forget_polls: Any
) -> None:
    owner, workspace = await team(client, mailbox)
    _, version = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    target = {"machine_ids": [machine["machine_id"]]}
    impossible = [
        {"index": 1, "status": "drift", "seconds": 1},
        {"index": 2, "status": "ok", "seconds": 1},
        {"index": 1, "status": "changed", "seconds": 1},
        {"index": 1, "status": "ok", "seconds": 1},
    ]

    await dispatch(client, owner, version, **target)
    forget_polls()
    applied = (await poll(client, machine["credential"])).json()
    finished_apply = await finish(
        client, machine["credential"], applied, exit_code=3, steps=impossible
    )
    await dispatch(client, owner, version, kind="check", **target)
    forget_polls()
    checked = (await poll(client, machine["credential"])).json()
    await finish(client, machine["credential"], checked, exit_code=3)
    apply_job = await job(client, owner, applied["job"]["id"])
    check_job = await job(client, owner, checked["job"]["id"])

    assert finished_apply.status_code == 204
    assert apply_job["outcome"] == "failed"
    assert apply_job["steps"] == [{"index": 1, "status": "changed", "seconds": 1}]
    assert apply_job["steps_rejected"] == 3
    assert apply_job["steps_reported"] is True
    assert check_job["outcome"] == "drift"


async def test_the_log_is_for_admins_and_outlives_the_blob_sweep(
    app: FastAPI,
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    forget_polls: Any,
) -> None:
    owner, workspace = await team(client, mailbox)
    viewer = await verified(client, mailbox, "viewer@example.com", "viewer")
    await invite_and_accept(
        client, mailbox, workspace, owner, viewer, email="viewer@example.com", role="viewer"
    )
    _, version = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    await dispatch(client, owner, version, machine_ids=[machine["machine_id"]])
    forget_polls()
    claimed = (await poll(client, machine["credential"])).json()
    await finish(client, machine["credential"], claimed, exit_code=0, log="secret=hunter2\n")
    job_id = claimed["job"]["id"]
    await sql(migrated_url, "UPDATE blobs SET touched_at = now() - interval '2 days'")
    await (await app.state.dishka_container.get(BlobSweep)).sweep(timedelta(days=1))

    as_viewer = await client.get(f"/api/v1/jobs/{job_id}", headers=viewer)
    viewer_log = await client.get(f"/api/v1/jobs/{job_id}/log", headers=viewer)
    owner_log = await client.get(f"/api/v1/jobs/{job_id}/log", headers=owner)
    await sql(migrated_url, f"UPDATE jobs SET log_hash = repeat('0', 64) WHERE id = '{job_id}'")
    missing = await client.get(f"/api/v1/jobs/{job_id}/log", headers=owner)

    assert as_viewer.status_code == 200
    assert as_viewer.json()["has_log"] is True
    assert viewer_log.status_code == 403
    assert owner_log.text == "secret=hunter2\n"
    assert missing.status_code == 404
    assert (await job(client, owner, job_id))["has_log"] is False


async def test_revoking_a_machine_fails_its_running_job_and_cancels_the_queued_ones(
    client: httpx.AsyncClient, mailbox: Mailbox, forget_polls: Any
) -> None:
    owner, workspace = await team(client, mailbox)
    _, version = await team_playbook(client, owner, workspace, private=True)
    _, other_version = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    target = {"machine_ids": [machine["machine_id"]]}
    running_id = (await dispatch(client, owner, version, **target)).json()["jobs"][0]["id"]
    forget_polls()
    await poll(client, machine["credential"])
    queued_id = (await dispatch(client, owner, other_version, **target)).json()["jobs"][0]["id"]

    await client.delete(f"/api/v1/machines/{machine['machine_id']}", headers=owner)
    running = await job(client, owner, running_id)
    queued = await job(client, owner, queued_id)

    assert (running["state"], running["outcome"], running["error"]) == (
        "finished",
        "failed",
        "machine revoked",
    )
    assert (queued["state"], queued["error"]) == ("cancelled", "machine revoked")


async def test_strangers_are_refused_and_a_machine_sees_only_its_own_jobs(
    client: httpx.AsyncClient, mailbox: Mailbox, forget_polls: Any
) -> None:
    owner, workspace = await team(client, mailbox)
    stranger = await verified(client, mailbox, "stranger@example.com", "stranger")
    _, version = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    mine = await ready_machine(client, token["token"], "web-1")
    other = await ready_machine(client, token["token"], "web-2")
    job_id = (await dispatch(client, owner, version, machine_ids=[mine["machine_id"]])).json()[
        "jobs"
    ][0]["id"]
    forget_polls()
    claimed = (await poll(client, mine["credential"])).json()

    read = await client.get(f"/api/v1/jobs/{job_id}", headers=stranger)
    sent = await dispatch(client, stranger, version, machine_ids=[mine["machine_id"]])
    foreign = await client.post(
        f"/api/v1/agent/jobs/{job_id}/progress",
        headers=bearer(other["credential"]),
        json={"lease": claimed["lease"], "steps": []},
    )
    listed = await client.get(f"{WORKSPACES}/{workspace}/machines", headers=stranger)

    assert (read.status_code, sent.status_code) == (403, 403)
    assert foreign.status_code == 404
    assert listed.status_code == 403
