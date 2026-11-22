"""Job signatures (`COMMAND_CHANNEL_SPEC.md`, SIGNING_V2 V3): a claimed job always carries a
signature bound to its own row, an unsigned row is never handed out, and an operator's drift check
waits unsigned until the worker re-checks it."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from dishka import Scope

from src.app.application.change_requests.check_signing import SignOperatorChecks
from src.app.application.machine_jobs.tasks import SignChecksTask
from src.app.domain.signing.comments import JOB_COMMENT_PATTERN
from tests.e2e.test_access_tokens import sql
from tests.e2e.test_fleet import team
from tests.e2e.test_machine_jobs import dispatch, forget_polls, poll, ready_machine
from tests.e2e.test_machines import machine_token
from tests.e2e.test_operators import create, invoke
from tests.e2e.test_signed_scripts import SIGNING_KEY, trusted_comment
from tests.e2e.test_workspaces import team_playbook

if TYPE_CHECKING:
    from datetime import datetime

    import httpx
    from fastapi import FastAPI

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

__all__ = ["forget_polls"]


async def verified_job(client: httpx.AsyncClient, claimed: dict[str, Any]) -> str | None:
    key = (await client.get(SIGNING_KEY)).json()
    line = claimed["job_signature"].splitlines()[2].removeprefix("trusted comment: ")
    return trusted_comment(key["public_key"], line.encode(), claimed["job_signature"])


async def expected_line(
    client: httpx.AsyncClient, migrated_url: str, claimed: dict[str, Any], machine_id: str
) -> str:
    key = (await client.get(SIGNING_KEY)).json()
    job = claimed["job"]
    rows = await sql(migrated_url, f"SELECT expires_at FROM jobs WHERE id = '{job['id']}'")
    expires_at: datetime = rows[0][0]  # type: ignore[assignment]
    not_after = int((expires_at + timedelta(minutes=2)).timestamp())
    return (
        f"script.sh-job 1 job={job['id']} machine={machine_id} kind={job['kind']} "
        f"version={job['version_id']} not_after={not_after} key={key['key_id']}"
    )


async def run_sign_checks(app: FastAPI, migrated_url: str) -> int:
    queued = await sql(
        migrated_url,
        "UPDATE tasks SET state = 'done', finished_at = now() "
        "WHERE kind = 'machine_jobs.sign_checks' AND state = 'queued' RETURNING payload",
    )
    for (payload,) in queued:
        async with app.state.dishka_container(scope=Scope.REQUEST) as scope:
            await (await scope.get(SignOperatorChecks)).execute(
                SignChecksTask.model_validate(payload)
            )
    return len(queued)


async def test_the_claim_skips_an_unsigned_row_and_hands_out_one_bound_to_its_own_job(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str, forget_polls: Any
) -> None:
    """The hand-inserted row is older, so it would be claimed first if the claim did not demand
    a signature."""
    owner, workspace = await team(client, mailbox)
    _, version = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    dispatched = await dispatch(client, owner, version, machine_ids=[machine["machine_id"]])
    assert dispatched.status_code == 201, dispatched.text
    forged = uuid.uuid4()
    await sql(
        migrated_url,
        "INSERT INTO jobs (id, workspace_id, machine_id, playbook_id, version_id, dispatch_id, "
        "requested_by_user_id, kind, state, created_at, expires_at) "
        f"SELECT '{forged}', workspace_id, machine_id, playbook_id, version_id, dispatch_id, "
        "requested_by_user_id, 'check', 'queued', now() - interval '1 hour', expires_at FROM jobs",
    )

    forget_polls()
    claimed = await poll(client, machine["credential"])
    after = await sql(migrated_url, f"SELECT state FROM jobs WHERE id = '{forged}'")

    assert claimed.status_code == 200, claimed.text
    body = claimed.json()
    assert body["job"]["id"] == dispatched.json()["jobs"][0]["id"]
    line = await verified_job(client, body)
    assert line is not None
    assert JOB_COMMENT_PATTERN.fullmatch(line)
    assert line == await expected_line(client, migrated_url, body, machine["machine_id"])
    assert after == [("queued",)]


async def test_an_operator_check_waits_unsigned_until_the_worker_signs_or_cancels_it(
    app: FastAPI,
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    forget_polls: Any,
) -> None:
    owner, workspace = await team(client, mailbox)
    _, version = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    kept = await ready_machine(client, token["token"], "web-1")
    held = await ready_machine(client, token["token"], "web-2")
    signed_by = await create(client, owner, workspace, risk_ceiling="propose")
    paused = await create(client, owner, workspace, risk_ceiling="propose")

    started = await invoke(
        app,
        signed_by["secret"],
        "request_drift_check",
        {"version_id": version, "machine_ids": [kept["machine_id"]]},
    )
    stopped = await invoke(
        app,
        paused["secret"],
        "request_drift_check",
        {"version_id": version, "machine_ids": [held["machine_id"]]},
    )
    assert started.ok, started.error
    assert stopped.ok, stopped.error
    unsigned = await sql(migrated_url, "SELECT count(*) FROM jobs WHERE signature IS NULL")
    forget_polls()
    early = await poll(client, kept["credential"])
    await client.post(f"/api/v1/operators/{paused['operator']['id']}/pause", headers=owner)

    ran = await run_sign_checks(app, migrated_url)
    forget_polls()
    claimed = await poll(client, kept["credential"])
    nothing = await poll(client, held["credential"])
    assert stopped.output is not None
    cancelled = await sql(
        migrated_url,
        "SELECT state, error, signature IS NULL FROM jobs "
        f"WHERE id = '{stopped.output['job_ids'][0]}'",
    )

    assert unsigned == [(2,)]
    assert early.status_code == 204
    assert ran == 2
    assert claimed.status_code == 200, claimed.text
    body = claimed.json()
    assert started.output is not None
    assert body["job"]["id"] == started.output["job_ids"][0]
    assert await verified_job(client, body) == await expected_line(
        client, migrated_url, body, kept["machine_id"]
    )
    assert nothing.status_code == 204
    assert cancelled == [("cancelled", "refused: operator_paused", True)]
