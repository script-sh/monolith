from __future__ import annotations

import asyncio
import contextlib
import uuid
from typing import TYPE_CHECKING, Any

import pytest
from dishka import Scope
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.application.ai.agent_route import AgentRoute
from src.app.application.capabilities.pipeline import InvokeCapability
from src.app.application.capabilities.proposals import OpenChangeRequest
from src.app.application.change_requests.use_cases import (
    ProposeChanges,
    RunRollout,
    SweepRollouts,
)
from src.app.application.common.ports.assistant_sessions import AssistantSessions
from src.app.application.common.ports.rate_limiter import RateLimiter
from src.app.application.common.ports.script_signer import ScriptSigner
from src.app.application.common.ports.unit_of_work import UnitOfWork
from src.app.application.common.signals import CommitSignals
from src.app.application.machine_jobs.use_cases import DispatchJobs
from src.app.application.playbooks.use_cases.validate_steps import ValidateSteps
from src.app.application.workspaces.notifications import Notifier
from src.app.domain.change_requests.request import ChangeRequestRepository
from src.app.domain.machine_jobs.job import JobRepository
from src.app.domain.operators.operator import OperatorEventLog, OperatorRepository
from src.app.domain.playbooks.repositories.approval_repository import ApprovalRepository
from src.app.domain.playbooks.repositories.compiled_script_repository import (
    CompiledScriptRepository,
)
from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
from src.app.domain.playbooks.repositories.version_repository import VersionRepository
from src.app.domain.steps.repositories.step_repository import StepRepository
from src.app.domain.workspaces.activity import ActivityLog
from src.app.domain.workspaces.machine_tokens import MachineTokenRepository
from src.app.domain.workspaces.policy import WorkspacePolicyRepository
from src.app.domain.workspaces.repositories import WorkspaceRepository
from src.app.infrastructure.persistence.sqlalchemy.repositories.change_request_repository import (
    SqlAlchemyChangeRequestRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.job_repository import (
    SqlAlchemyJobRepository,
)
from tests.e2e.test_access_tokens import bearer, sql
from tests.e2e.test_fleet import enrol, team
from tests.e2e.test_four_eyes import decide, four_eyes, two_admins
from tests.e2e.test_machine_jobs import dispatch, job, ready_machine
from tests.e2e.test_machines import machine_token
from tests.e2e.test_operators import DOUBLES, ScopedResolver, code, create, invoke
from tests.e2e.test_policies import set_policy
from tests.e2e.test_pull import PLAYBOOKS, package
from tests.e2e.test_workspaces import WORKSPACES, invite_and_accept, team_playbook, verified

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    import httpx
    from dishka import AsyncContainer
    from fastapi import FastAPI

    from src.app.application.capabilities.pipeline import CallResult
    from src.app.application.playbooks.dto.commands import NewStepCommand
    from src.app.application.playbooks.use_cases.validate_steps import ValidationDTO
    from src.app.domain.machine_jobs.job import NewJob
    from src.app.domain.steps.payloads.context import StepContext
    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

REQUESTS = "/api/v1/change-requests"
REFUSED_STEP = {"payload": {"module": "command", "argv": ["rm"]}}


async def proposer(
    client: httpx.AsyncClient, owner: dict[str, str], workspace: str, **bounds: Any
) -> dict[str, Any]:
    return await create(client, owner, workspace, risk_ceiling="propose", **bounds)


async def open_request(
    app: FastAPI, key: str, playbook: str, *steps: dict[str, Any], **extra: Any
) -> CallResult:
    return await invoke(
        app,
        key,
        "open_change_request",
        {
            "playbook_id": playbook,
            "steps": list(steps) or [package("nginx"), package("curl")],
            "rationale": "curl is needed for health checks",
            **extra,
        },
    )


def opened(result: CallResult) -> str:
    assert result.ok, result.error
    assert result.output is not None
    request_id: str = result.output["change_request_id"]
    return request_id


async def approve(
    client: httpx.AsyncClient, headers: dict[str, str], request_id: str
) -> httpx.Response:
    return await client.post(f"{REQUESTS}/{request_id}/approve", headers=headers, json={})


async def request_row(client: httpx.AsyncClient, headers: dict[str, str], request_id: str) -> Any:
    found = await client.get(f"{REQUESTS}/{request_id}", headers=headers)
    assert found.status_code == 200, found.text
    return found.json()


async def roll(app: FastAPI, migrated_url: str) -> int:
    queued = await sql(
        migrated_url,
        "UPDATE tasks SET state = 'done', finished_at = now() "
        "WHERE kind = 'change_requests.rollout' AND state = 'queued' RETURNING dedupe_key",
    )
    for (request_id,) in queued:
        async with app.state.dishka_container(scope=Scope.REQUEST) as scope:
            await (await scope.get(RunRollout)).execute(uuid.UUID(str(request_id)))
    return len(queued)


async def sweep(app: FastAPI) -> int:
    async with app.state.dishka_container(scope=Scope.REQUEST) as scope:
        swept: int = await (await scope.get(SweepRollouts)).execute()
        return swept


async def revoke_version(migrated_url: str, version_id: str) -> None:
    await sql(
        migrated_url,
        f"UPDATE playbook_versions SET revoked_at = now() WHERE id = '{version_id}'",
    )


async def versions_of(migrated_url: str, playbook: str) -> int:
    counted = await sql(
        migrated_url, f"SELECT count(*) FROM playbook_versions WHERE playbook_id = '{playbook}'"
    )
    return int(str(counted[0][0]))


async def test_a_refused_or_unchanged_proposal_stores_nothing(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    playbook, _ = await team_playbook(client, owner, workspace, private=True)
    made = await proposer(client, owner, workspace)
    await set_policy(client, owner, workspace, denylist=[{"kind": "package", "value": "telnet"}])

    gated = await open_request(app, made["secret"], playbook, REFUSED_STEP)
    banned = await open_request(app, made["secret"], playbook, package("telnet"))
    unchanged = await open_request(app, made["secret"], playbook, package("nginx"))
    stored = await sql(migrated_url, "SELECT count(*) FROM change_requests")

    assert gated.error is not None
    assert (gated.error["code"], gated.error["reason"]) == ("invalid_input", "gate_failed")
    assert gated.error["errors"][0]["loc"].startswith("steps")
    assert banned.error is not None
    assert (banned.error["code"], banned.error["reason"]) == ("invalid_input", "policy_violation")
    assert unchanged.error is not None
    assert (unchanged.error["code"], unchanged.error["reason"]) == ("conflict", "unchanged")
    assert stored == [(0,)]


async def test_scope_and_limits_name_their_bound_and_a_race_cannot_overshoot(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    playbook, _ = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    prod = await enrol(client, token["token"], "web-prod", "env=prod")
    dev = await enrol(client, token["token"], "web-dev", "env=dev")
    second = await enrol(client, token["token"], "web-prod-2", "env=prod")
    made = await proposer(
        client,
        owner,
        workspace,
        selector="env=prod",
        limits={"open_change_requests": 2, "max_machines": 1},
    )
    key = made["secret"]

    outside = await open_request(
        app, key, playbook, rollout={"machine_ids": [prod["machine_id"], dev["machine_id"]]}
    )
    too_many = await open_request(
        app, key, playbook, rollout={"machine_ids": [prod["machine_id"], second["machine_id"]]}
    )
    first = await open_request(app, key, playbook, package("nginx"), package("jq"))
    racing = await asyncio.gather(
        open_request(app, key, playbook, package("nginx"), package("git")),
        open_request(app, key, playbook, package("nginx"), package("vim")),
    )
    pending = await sql(
        migrated_url,
        f"SELECT count(*) FROM change_requests WHERE operator_id = '{made['operator']['id']}'",
    )

    assert code(outside) == "out_of_scope"
    assert outside.error is not None
    assert "selector" in outside.error["bound"]
    assert too_many.error is not None
    assert (too_many.error["code"], too_many.error["bound"]) == ("conflict", "max_machines")
    assert first.ok
    assert sorted(result.ok for result in racing) == [False, True]
    refused = next(result for result in racing if not result.ok)
    assert refused.error is not None
    assert refused.error["bound"] == "open_change_requests"
    assert pending == [(2,)]


async def test_approval_mints_the_proposal_as_the_approver_and_rejection_mints_nothing(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    viewer = await verified(client, mailbox, "viewer@example.com", "viewer")
    await invite_and_accept(
        client, mailbox, workspace, owner, viewer, email="viewer@example.com", role="viewer"
    )
    playbook, base = await team_playbook(client, owner, workspace, private=True)
    made = await proposer(client, owner, workspace)
    approved_id = opened(await open_request(app, made["secret"], playbook))
    rejected_id = opened(
        await open_request(app, made["secret"], playbook, package("nginx"), package("git"))
    )

    by_key = await client.post(
        f"{REQUESTS}/{approved_id}/approve", headers=bearer(made["secret"]), json={}
    )
    by_viewer = await approve(client, viewer, approved_id)
    approved = await approve(client, owner, approved_id)
    twice = await approve(client, owner, approved_id)
    rejected = await client.post(
        f"{REQUESTS}/{rejected_id}/reject", headers=owner, json={"reason": "not now"}
    )
    version_id = approved.json()["version_id"]
    version = (await client.get(f"/api/v1/versions/{version_id}", headers=owner)).json()
    listed = await client.get(f"{WORKSPACES}/{workspace}/change-requests", headers=viewer)
    events = await sql(
        migrated_url,
        "SELECT action FROM workspace_events WHERE action LIKE 'change_request.%' ORDER BY id",
    )

    assert by_key.status_code == 401
    assert by_viewer.status_code == 403
    assert approved.status_code == 200, approved.text
    assert approved.json()["state"] == "approved"
    assert approved.json()["base_version_id"] == base
    assert approved.json()["rollout_state"] == "none"
    assert [step["payload"]["name"] for step in version["steps"]] == ["nginx", "curl"]
    assert twice.status_code == 409
    assert twice.json()["error"]["code"] == "change_request_decided"
    assert rejected.json()["state"] == "rejected"
    assert rejected.json()["version_id"] is None
    assert rejected.json()["reason"] == "not now"
    assert await versions_of(migrated_url, playbook) == 2
    assert listed.json()["total"] == 2
    assert [str(row[0]) for row in events] == [
        "change_request.approved",
        "change_request.rejected",
    ]


async def test_a_stale_request_mints_nothing_and_a_gate_failure_keeps_it_pending(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    playbook, _ = await team_playbook(client, owner, workspace, private=True)
    made = await proposer(client, owner, workspace)
    stale_id = opened(await open_request(app, made["secret"], playbook))
    await client.post(
        f"{PLAYBOOKS}/{playbook}/versions", headers=owner, json={"steps": [package("jq")]}
    )
    fresh_id = opened(await open_request(app, made["secret"], playbook, package("telnet")))
    await set_policy(client, owner, workspace, denylist=[{"kind": "package", "value": "telnet"}])

    stale = await approve(client, owner, stale_id)
    banned = await approve(client, owner, fresh_id)
    still = await request_row(client, owner, fresh_id)

    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "change_request_stale"
    assert banned.status_code == 422
    assert banned.json()["error"]["code"] == "policy_violation"
    assert (still["state"], still["version_id"]) == ("pending", None)
    assert await versions_of(migrated_url, playbook) == 2


async def test_an_approval_racing_a_supersede_has_exactly_one_winner(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    playbook, _ = await team_playbook(client, owner, workspace, private=True)
    made = await proposer(client, owner, workspace)
    first = opened(await open_request(app, made["secret"], playbook))

    approval, superseding = await asyncio.gather(
        approve(client, owner, first),
        open_request(
            app, made["secret"], playbook, package("nginx"), package("git"), supersedes=first
        ),
    )
    state = await request_row(client, owner, first)

    assert (approval.status_code == 200) != superseding.ok
    assert state["state"] == ("approved" if approval.status_code == 200 else "superseded")
    assert await versions_of(migrated_url, playbook) == (2 if approval.status_code == 200 else 1)


async def test_the_worker_rolls_out_as_the_operator_and_skips_what_left(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    playbook, _ = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    kept = await ready_machine(client, token["token"], "web-1", "env=prod")
    gone = await ready_machine(client, token["token"], "web-2", "env=prod")
    lone = await ready_machine(client, token["token"], "web-3", "env=prod")
    made = await proposer(client, owner, workspace, selector="env=prod")
    rolled_id = opened(
        await open_request(
            app,
            made["secret"],
            playbook,
            rollout={"machine_ids": [kept["machine_id"], gone["machine_id"]]},
        )
    )
    failed_id = opened(
        await open_request(
            app,
            made["secret"],
            playbook,
            package("nginx"),
            package("git"),
            rollout={"machine_ids": [lone["machine_id"]]},
        )
    )
    await client.delete(f"/api/v1/machines/{gone['machine_id']}", headers=owner)

    approved = await approve(client, owner, rolled_id)
    before = await request_row(client, owner, rolled_id)
    ran = await roll(app, migrated_url)
    rolled = await request_row(client, owner, rolled_id)
    detail = await invoke(
        app, made["secret"], "get_change_request", {"change_request_id": rolled_id}
    )
    one_job = await job(client, owner, rolled["jobs"][0]["job_id"])
    await client.delete(f"/api/v1/machines/{lone['machine_id']}", headers=owner)
    await client.post(f"{REQUESTS}/{failed_id}/reject", headers=owner, json={})

    assert approved.json()["rollout_state"] == "waiting"
    assert before["jobs"] == []
    assert ran == 1
    assert rolled["rollout_state"] == "dispatched"
    assert [item["machine_name"] for item in rolled["jobs"]] == ["web-1"]
    assert rolled["rollout"]["skipped"] == [{"machine_id": gone["machine_id"], "reason": "revoked"}]
    assert one_job["requested_by"] is None
    assert one_job["requested_by_operator"]["id"] == made["operator"]["id"]
    assert one_job["change_request_id"] == rolled_id
    assert detail.ok
    assert detail.output is not None
    assert [item["machine_name"] for item in detail.output["jobs"]] == ["web-1"]


async def test_a_rollout_with_every_machine_gone_fails_but_the_approval_stands(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    playbook, _ = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    made = await proposer(client, owner, workspace)
    request_id = opened(
        await open_request(
            app, made["secret"], playbook, rollout={"machine_ids": [machine["machine_id"]]}
        )
    )
    await client.delete(f"/api/v1/machines/{machine['machine_id']}", headers=owner)

    approved = await approve(client, owner, request_id)
    await roll(app, migrated_url)
    after = await request_row(client, owner, request_id)

    assert approved.status_code == 200
    assert (after["state"], after["rollout_state"]) == ("approved", "failed")
    assert after["rollout_reason"] == "no machine could take it"
    assert [item["reason"] for item in after["rollout"]["skipped"]] == ["revoked"]
    assert after["version_id"] is not None


async def test_four_eyes_holds_the_rollout_until_a_second_admin_and_ends_it_on_rejection(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, admin, workspace = await two_admins(client, mailbox)
    playbook, _ = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    made = await proposer(client, owner, workspace)
    rollout = {"rollout": {"machine_ids": [machine["machine_id"]]}}
    held_id = opened(await open_request(app, made["secret"], playbook, **rollout))
    approved = await approve(client, owner, held_id)
    await roll(app, migrated_url)
    waiting = await request_row(client, owner, held_id)
    await sql(migrated_url, "UPDATE change_requests SET decided_at = now() - interval '5 minutes'")
    swept = await sweep(app)

    released = await decide(client, admin, approved.json()["version_id"], "approve")
    ran = await roll(app, migrated_url)
    dispatched = await request_row(client, owner, held_id)

    ended_id = opened(
        await open_request(
            app, made["secret"], playbook, package("nginx"), package("git"), **rollout
        )
    )
    ended = await approve(client, owner, ended_id)
    await decide(client, admin, ended.json()["version_id"], "reject")
    await roll(app, migrated_url)
    cancelled = await request_row(client, owner, ended_id)

    assert waiting["rollout_state"] == "waiting"
    assert swept == 0
    assert released.status_code == 204, released.text
    assert ran == 1
    assert dispatched["rollout_state"] == "dispatched"
    assert (cancelled["rollout_state"], cancelled["rollout_reason"]) == (
        "cancelled",
        "version rejected",
    )


async def test_turning_four_eyes_off_dispatches_a_waiting_rollout(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, _, workspace = await two_admins(client, mailbox)
    playbook, _ = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    made = await proposer(client, owner, workspace)
    request_id = opened(
        await open_request(
            app, made["secret"], playbook, rollout={"machine_ids": [machine["machine_id"]]}
        )
    )
    await approve(client, owner, request_id)
    await roll(app, migrated_url)

    await four_eyes(client, owner, workspace, on=False)
    ran = await roll(app, migrated_url)

    assert ran == 1
    assert (await request_row(client, owner, request_id))["rollout_state"] == "dispatched"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("revoke_version", "version revoked"),
        ("pause", "operator paused"),
        ("revoke_operator", "operator revoked"),
        ("freeze", "operators frozen"),
        ("newer_version", "version superseded"),
        ("narrow_list", "out of scope"),
    ],
)
async def test_each_change_since_the_approval_cancels_the_rollout_with_its_reason(
    app: FastAPI,
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    change: str,
    reason: str,
) -> None:
    owner, workspace = await team(client, mailbox)
    playbook, _ = await team_playbook(client, owner, workspace, private=True)
    other, _ = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    made = await proposer(client, owner, workspace)
    operator = f"/api/v1/operators/{made['operator']['id']}"
    request_id = opened(
        await open_request(
            app, made["secret"], playbook, rollout={"machine_ids": [machine["machine_id"]]}
        )
    )
    version_id = (await approve(client, owner, request_id)).json()["version_id"]

    if change == "revoke_version":
        await revoke_version(migrated_url, version_id)
    elif change == "pause":
        await client.post(f"{operator}/pause", headers=owner)
    elif change == "revoke_operator":
        await client.delete(operator, headers=owner)
    elif change == "freeze":
        await client.put(
            f"{WORKSPACES}/{workspace}/operators/frozen", headers=owner, json={"frozen": True}
        )
    elif change == "newer_version":
        await client.post(
            f"{PLAYBOOKS}/{playbook}/versions", headers=owner, json={"steps": [package("jq")]}
        )
    else:
        await client.patch(operator, headers=owner, json={"playbook_ids": [other]})
    await roll(app, migrated_url)
    after = await request_row(client, owner, request_id)
    jobs = await sql(migrated_url, "SELECT count(*) FROM jobs")

    assert (after["rollout_state"], after["rollout_reason"]) == ("cancelled", reason)
    assert jobs == [(0,)]


async def test_a_freeze_cancels_queued_operator_jobs_and_refuses_the_next_check(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, workspace = await team(client, mailbox)
    _, version = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    made = await proposer(client, owner, workspace)
    check = {"version_id": version, "machine_ids": [machine["machine_id"]]}
    started = await invoke(app, made["secret"], "request_drift_check", check)
    assert started.ok, started.error
    assert started.output is not None
    person = await dispatch(client, owner, version, machine_ids=check["machine_ids"])

    await client.put(
        f"{WORKSPACES}/{workspace}/operators/frozen", headers=owner, json={"frozen": True}
    )
    refused = await invoke(app, made["secret"], "request_drift_check", check)
    operator_job = await job(client, owner, started.output["job_ids"][0])
    person_job = await job(client, owner, person.json()["jobs"][0]["id"])

    assert person.status_code == 201
    assert person_job["state"] == "queued"
    assert (operator_job["state"], operator_job["error"]) == ("cancelled", "operators frozen")
    assert code(refused) == "workspace_frozen"


async def test_a_freeze_racing_a_drift_check_in_a_workspace_without_a_policy_row(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    _, version = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    machines = [await ready_machine(client, token["token"], f"web-{i}") for i in range(3)]
    made = await proposer(client, owner, workspace)
    assert (
        await sql(
            migrated_url, f"SELECT 1 FROM workspace_policies WHERE workspace_id = '{workspace}'"
        )
        == []
    )

    await asyncio.gather(
        *(
            invoke(
                app,
                made["secret"],
                "request_drift_check",
                {"version_id": version, "machine_ids": [each["machine_id"]]},
            )
            for each in machines
        ),
        client.put(
            f"{WORKSPACES}/{workspace}/operators/frozen", headers=owner, json={"frozen": True}
        ),
    )
    queued = await sql(
        migrated_url,
        "SELECT count(*) FROM jobs WHERE state = 'queued' AND requested_by_operator_id IS NOT NULL",
    )

    assert queued == [(0,)]


async def test_drift_checks_skip_a_queued_check_and_stop_at_the_daily_count(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, workspace = await team(client, mailbox)
    _, version = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    first = await ready_machine(client, token["token"], "web-1")
    second = await ready_machine(client, token["token"], "web-2")
    made = await proposer(client, owner, workspace, limits={"checks_per_day": 3})

    def on(*machines: dict[str, Any]) -> dict[str, Any]:
        return {"version_id": version, "machine_ids": [each["machine_id"] for each in machines]}

    started = await invoke(app, made["secret"], "request_drift_check", on(first))
    again = await invoke(app, made["secret"], "request_drift_check", on(first, second))
    over = await invoke(app, made["secret"], "request_drift_check", on(first, second))

    assert started.ok
    assert again.output is not None
    assert again.output["skipped"] == [
        {"machine_id": first["machine_id"], "reason": "already_queued"}
    ]
    assert len(again.output["job_ids"]) == 1
    assert over.error is not None
    assert (over.error["code"], over.error["bound"]) == ("rate_limited", "checks_per_day")


async def test_an_operator_sees_withdraws_and_supersedes_only_its_own(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, workspace = await team(client, mailbox)
    playbook, _ = await team_playbook(client, owner, workspace, private=True)
    mine = await proposer(client, owner, workspace)
    theirs = await proposer(client, owner, workspace)
    their_id = opened(await open_request(app, theirs["secret"], playbook))
    my_id = opened(await open_request(app, mine["secret"], playbook))
    decided_id = opened(
        await open_request(app, mine["secret"], playbook, package("nginx"), package("git"))
    )
    await client.post(f"{REQUESTS}/{decided_id}/reject", headers=owner, json={})

    peek = await invoke(app, mine["secret"], "get_change_request", {"change_request_id": their_id})
    take = await open_request(
        app, mine["secret"], playbook, package("nginx"), package("vim"), supersedes=their_id
    )
    late = await invoke(
        app, mine["secret"], "withdraw_change_request", {"change_request_id": decided_id}
    )
    withdrawn = await invoke(
        app, mine["secret"], "withdraw_change_request", {"change_request_id": my_id}
    )
    listed = await invoke(app, mine["secret"], "list_change_requests", {"state": "withdrawn"})

    assert code(peek) == "not_found"
    assert take.error is not None
    assert (take.error["code"], take.error["reason"]) == ("conflict", "not_supersedable")
    assert late.error is not None
    assert (late.error["code"], late.error["reason"]) == ("conflict", "decided")
    assert withdrawn.ok
    assert listed.output is not None
    assert [item["id"] for item in listed.output["change_requests"]] == [my_id]
    assert (await request_row(client, owner, their_id))["state"] == "pending"


async def test_revoking_the_operator_or_deleting_the_playbook_withdraws_pending_requests(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, workspace = await team(client, mailbox)
    playbook, _ = await team_playbook(client, owner, workspace, private=True)
    doomed, _ = await team_playbook(client, owner, workspace, private=True)
    revoked = await proposer(client, owner, workspace)
    kept = await proposer(client, owner, workspace)
    by_revoked = opened(await open_request(app, revoked["secret"], playbook))
    on_doomed = opened(await open_request(app, kept["secret"], doomed))

    await client.delete(f"/api/v1/operators/{revoked['operator']['id']}", headers=owner)
    deleted = await client.post(
        f"{PLAYBOOKS}/{doomed}/delete", headers=owner, json={"confirm_title": "Nginx"}
    )
    assert deleted.status_code == 204, deleted.text

    assert (await request_row(client, owner, by_revoked))["state"] == "withdrawn"
    assert (await request_row(client, owner, on_doomed))["state"] == "withdrawn"


async def test_a_rollback_proposal_restores_its_own_playbooks_live_version(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    playbook, first = await team_playbook(client, owner, workspace, private=True)
    other, other_version = await team_playbook(client, owner, workspace, private=True)
    await client.post(
        f"{PLAYBOOKS}/{playbook}/versions", headers=owner, json={"steps": [package("jq")]}
    )
    made = await proposer(client, owner, workspace)

    def back_to(version: str) -> dict[str, Any]:
        return {"playbook_id": playbook, "to_version_id": version, "rationale": "jq broke it"}

    foreign = await invoke(app, made["secret"], "propose_rollback", back_to(other_version))
    restored_id = opened(await invoke(app, made["secret"], "propose_rollback", back_to(first)))
    approved = await approve(client, owner, restored_id)
    version = (
        await client.get(f"/api/v1/versions/{approved.json()['version_id']}", headers=owner)
    ).json()
    await revoke_version(migrated_url, first)
    revoked = await invoke(app, made["secret"], "propose_rollback", back_to(first))

    assert other
    assert code(foreign) == "not_found"
    assert approved.json()["restored_from_version_id"] == first
    assert version["restored_from_version_id"] == first
    assert [step["payload"]["name"] for step in version["steps"]] == ["nginx"]
    assert revoked.error is not None
    assert (revoked.error["code"], revoked.error["reason"]) == ("conflict", "version_revoked")


class RacedJobs(SqlAlchemyJobRepository):
    def __init__(self, session: AsyncSession, migrated_url: str, rival: dict[str, str]) -> None:
        super().__init__(session)
        self._migrated_url = migrated_url
        self._rival = rival
        self.raced = 0

    async def _insert(self, jobs: Sequence[NewJob]) -> None:
        if not self.raced:
            self.raced += 1
            job = jobs[0]
            await sql(
                self._migrated_url,
                "INSERT INTO jobs (id, workspace_id, machine_id, playbook_id, version_id, "
                "dispatch_id, kind, state, created_at, expires_at) VALUES ("
                f"'{uuid.uuid4()}', '{job.workspace_id.value}', '{job.machine_id}', "
                f"'{job.playbook_id}', '{self._rival['version']}', '{uuid.uuid4()}', 'apply', "
                "'queued', now(), now() + interval '1 hour')",
            )
        await super()._insert(jobs)


async def test_a_dispatch_race_inside_the_rollout_keeps_the_handlers_transaction(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    playbook, base = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    made = await proposer(client, owner, workspace)
    request_id = opened(
        await open_request(
            app, made["secret"], playbook, rollout={"machine_ids": [machine["machine_id"]]}
        )
    )
    await approve(client, owner, request_id)
    await sql(migrated_url, "DELETE FROM tasks WHERE kind = 'change_requests.rollout'")

    async with app.state.dishka_container(scope=Scope.REQUEST) as scope:
        jobs = RacedJobs(await scope.get(AsyncSession), migrated_url, {"version": base})
        unit_of_work = await scope.get(UnitOfWork)
        await RunRollout(
            await scope.get(ChangeRequestRepository),
            await scope.get(VersionRepository),
            await scope.get(ApprovalRepository),
            await scope.get(WorkspacePolicyRepository),
            await scope.get(OperatorRepository),
            DispatchJobs(
                await scope.get(VersionRepository),
                await scope.get(CompiledScriptRepository),
                await scope.get(ApprovalRepository),
                await scope.get(WorkspacePolicyRepository),
                await scope.get(MachineTokenRepository),
                jobs,
                await scope.get(ActivityLog),
                unit_of_work,
                await scope.get(CommitSignals),
                await scope.get(ScriptSigner),
            ),
            unit_of_work,
        ).execute(uuid.UUID(request_id))
    after = await request_row(client, owner, request_id)
    states = await sql(migrated_url, "SELECT state, change_request_id FROM jobs ORDER BY state")

    assert jobs.raced == 1
    assert after["rollout_state"] == "dispatched"
    assert [(str(state), str(owner_id)) for state, owner_id in states] == [
        ("cancelled", "None"),
        ("queued", request_id),
    ]


class PausesInGate(ValidateSteps):
    def __init__(self, real: ValidateSteps, during_gate: Callable[[], Awaitable[object]]) -> None:
        self._real = real
        self._during_gate = during_gate

    async def run(
        self,
        *,
        targets: Sequence[str],
        context: StepContext | None,
        steps: Sequence[NewStepCommand],
    ) -> ValidationDTO:
        await self._during_gate()
        return await self._real.run(targets=targets, context=context, steps=steps)


class MeetsAtTheCount(SqlAlchemyChangeRequestRepository):
    def __init__(self, session: AsyncSession, meet: asyncio.Barrier) -> None:
        super().__init__(session)
        self._meet = meet

    async def count_pending(
        self, operator_id: uuid.UUID, *, requested_for_user_id: int | None = None
    ) -> int:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._meet.wait(), 1)
        return await super().count_pending(operator_id, requested_for_user_id=requested_for_user_id)


class GateResolver(ScopedResolver):
    def __init__(
        self,
        scope: AsyncContainer,
        during_gate: Callable[[], Awaitable[object]],
        meet: asyncio.Barrier | None = None,
    ) -> None:
        super().__init__(scope)
        self._container = scope
        self._during_gate = during_gate
        self._meet = meet

    async def resolve[C](self, cls: type[C]) -> C:
        if cls is not OpenChangeRequest:
            return await super().resolve(cls)
        get = self._container.get
        propose = ProposeChanges(
            await get(PlaybookRepository),
            await get(VersionRepository),
            await get(StepRepository),
            await get(WorkspacePolicyRepository),
            PausesInGate(await get(ValidateSteps), self._during_gate),
            await get(OperatorRepository),
            await get(ChangeRequestRepository)
            if self._meet is None
            else MeetsAtTheCount(await get(AsyncSession), self._meet),
            await get(JobRepository),
            await get(Notifier),
            await get(UnitOfWork),
            await get(AssistantSessions),
            await get(OperatorEventLog),
        )
        return OpenChangeRequest(propose)  # type: ignore[return-value]


async def gated_open(
    app: FastAPI,
    key: str,
    playbook: str,
    added: str,
    during_gate: Callable[[], Awaitable[object]],
    meet: asyncio.Barrier | None = None,
) -> CallResult:
    async with app.state.dishka_container(scope=Scope.REQUEST) as scope:
        return await InvokeCapability(
            await scope.get(OperatorRepository),
            await scope.get(OperatorEventLog),
            await scope.get(WorkspaceRepository),
            GateResolver(scope, during_gate, meet),
            await scope.get(RateLimiter),
            await scope.get(UnitOfWork),
            await scope.get(AssistantSessions),
            await scope.get(AgentRoute),
            DOUBLES,
        ).execute(
            key,
            "open_change_request",
            {
                "playbook_id": playbook,
                "steps": [package("nginx"), package(added)],
                "rationale": "racing",
            },
        )


async def test_two_opens_meeting_at_the_count_cannot_both_take_the_last_slot(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    playbook, _ = await team_playbook(client, owner, workspace, private=True)
    made = await proposer(client, owner, workspace, limits={"open_change_requests": 1})
    met = asyncio.Barrier(2)

    async def through() -> None:
        return None

    racing = await asyncio.gather(
        gated_open(app, made["secret"], playbook, "git", through, met),
        gated_open(app, made["secret"], playbook, "vim", through, met),
    )
    stored = await sql(migrated_url, "SELECT count(*) FROM change_requests")

    assert sorted(result.ok for result in racing) == [False, True]
    refused = next(result for result in racing if not result.ok)
    assert refused.error is not None
    assert refused.error["bound"] == "open_change_requests"
    assert stored == [(1,)]


async def test_a_revoke_committed_while_an_open_is_in_its_gate_leaves_nothing_pending(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    playbook, _ = await team_playbook(client, owner, workspace, private=True)
    made = await proposer(client, owner, workspace)

    async def revoke() -> object:
        return await client.delete(f"/api/v1/operators/{made['operator']['id']}", headers=owner)

    result = await gated_open(app, made["secret"], playbook, "jq", revoke)
    stored = await sql(migrated_url, "SELECT count(*) FROM change_requests")

    assert code(result) == "unauthenticated"
    assert stored == [(0,)]


async def test_the_sweep_recovers_a_lost_enqueue_after_a_minute(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    playbook, _ = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")
    made = await proposer(client, owner, workspace)
    request_id = opened(
        await open_request(
            app, made["secret"], playbook, rollout={"machine_ids": [machine["machine_id"]]}
        )
    )
    await approve(client, owner, request_id)
    await sql(migrated_url, "DELETE FROM tasks WHERE kind = 'change_requests.rollout'")

    fresh = await sweep(app)
    await sql(migrated_url, "UPDATE change_requests SET decided_at = now() - interval '2 minutes'")
    late = await sweep(app)
    ran = await roll(app, migrated_url)

    assert (fresh, late, ran) == (0, 1, 1)
    assert (await request_row(client, owner, request_id))["rollout_state"] == "dispatched"


async def test_a_machine_outside_the_narrowed_selector_is_skipped_at_rollout(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    playbook, _ = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    web = await ready_machine(client, token["token"], "web-1", "role=web", "env=prod")
    db = await ready_machine(client, token["token"], "db-1", "role=db", "env=prod")
    made = await proposer(client, owner, workspace, selector="env=prod")
    request_id = opened(
        await open_request(
            app,
            made["secret"],
            playbook,
            rollout={"machine_ids": [web["machine_id"], db["machine_id"]]},
        )
    )
    await approve(client, owner, request_id)
    await client.patch(
        f"/api/v1/operators/{made['operator']['id']}",
        headers=owner,
        json={"selector": "env=prod,role=web"},
    )

    await roll(app, migrated_url)
    after = await request_row(client, owner, request_id)

    assert [item["machine_name"] for item in after["jobs"]] == ["web-1"]
    assert after["rollout"]["skipped"] == [
        {"machine_id": db["machine_id"], "reason": "out_of_scope"}
    ]


async def test_a_proposed_step_left_unchanged_reads_exactly_like_its_base_step(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, workspace = await team(client, mailbox)
    playbook, _ = await team_playbook(client, owner, workspace, private=True)
    made = await proposer(client, owner, workspace)
    loose = {"payload": {"name": "nginx", "module": "package"}, "context": {}}

    request_id = opened(
        await open_request(
            app, made["secret"], playbook, loose, package("curl"), targets=["alpine", "ubuntu"]
        )
    )
    detail = await request_row(client, owner, request_id)

    assert detail["proposed_steps"][0] == detail["base_steps"][0]
    assert [step["index"] for step in detail["proposed_steps"]] == [0, 1]
    assert detail["proposed_steps"][1]["hash_id"] != detail["base_steps"][0]["hash_id"]
    assert detail["targets"] == ["ubuntu", "alpine"]
    assert detail["base_targets"] == ["ubuntu"]
    assert detail["context"] is None
