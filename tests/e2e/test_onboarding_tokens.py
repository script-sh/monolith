"""The onboarding token (ONBOARDING_PLAN O1): what closes is the enrolment window, never the token,
because an enrolled machine pulls as the token it enrolled with."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.app.infrastructure.persistence.sqlalchemy.repositories.machine_token_repository import (
    SqlAlchemyMachineTokenRepository,
)
from tests.e2e.test_access_tokens import bearer, private_playbook, sql
from tests.e2e.test_assistant_operator import personal_of
from tests.e2e.test_fleet import ENROL, HEARTBEAT, enrol, facts
from tests.e2e.test_machines import pull_status
from tests.e2e.test_pull import sign_in
from tests.e2e.test_workspaces import WORKSPACES

if TYPE_CHECKING:
    import httpx

pytestmark = pytest.mark.integration


async def onboarding_token(
    client: httpx.AsyncClient, headers: dict[str, str], workspace_id: str
) -> dict[str, Any]:
    created = await client.post(
        f"{WORKSPACES}/{workspace_id}/machine-tokens/onboarding", headers=headers
    )
    assert created.status_code == 201, created.text
    token: dict[str, Any] = created.json()
    return token


async def tokens_by_id(
    client: httpx.AsyncClient, headers: dict[str, str], workspace_id: str
) -> dict[int, dict[str, Any]]:
    listed = await client.get(f"{WORKSPACES}/{workspace_id}/machine-tokens", headers=headers)
    assert listed.status_code == 200, listed.text
    return {item["id"]: item for item in listed.json()["items"]}


async def enrol_status(client: httpx.AsyncClient, token: str, name: str) -> int:
    answered = await client.post(
        ENROL, headers=bearer(token), json={"name": name, "facts": facts(hostname=name)}
    )
    return answered.status_code


async def an_hour_passes(migrated_url: str, token_id: int) -> None:
    await sql(
        migrated_url,
        "UPDATE machine_tokens SET enroll_until = enroll_until - interval '61 minutes', "
        f"expires_at = expires_at - interval '61 minutes' WHERE id = {token_id}",
    )


async def manual_tokens(migrated_url: str, workspace_id: str, count: int, start: int = 0) -> None:
    await sql(
        migrated_url,
        "INSERT INTO machine_tokens (workspace_id, name, prefix, token_hash, all_playbooks) "
        f"SELECT '{workspace_id}', 'm' || g, 'ssmt_manual', md5(g::text) || md5('x' || g), true "
        f"FROM generate_series({start + 1}, {start + count}) g",
    )


async def test_an_unused_token_dies_with_its_window(
    client: httpx.AsyncClient, migrated_url: str
) -> None:
    owner = await sign_in(client)
    workspace = await personal_of(client, owner)
    _, version = await private_playbook(client, owner)
    token = await onboarding_token(client, owner, workspace)
    opened_before = await pull_status(client, version, token["token"])

    await an_hour_passes(migrated_url, token["id"])
    pulled = await pull_status(client, version, token["token"])
    enrolled = await enrol_status(client, token["token"], "late")

    assert opened_before == 200
    assert pulled == 404
    assert enrolled == 401


async def test_past_its_window_the_token_enrols_nothing_and_its_machine_keeps_pulling(
    client: httpx.AsyncClient, migrated_url: str
) -> None:
    owner = await sign_in(client)
    workspace = await personal_of(client, owner)
    _, version = await private_playbook(client, owner)
    token = await onboarding_token(client, owner, workspace)
    machine = await enrol(client, token["token"], "first")

    await an_hour_passes(migrated_url, token["id"])
    late = await enrol_status(client, token["token"], "late")
    pulled = await pull_status(client, version, machine["credential"])
    beat = await client.post(HEARTBEAT, headers=bearer(machine["credential"]), json={})
    listed = (await tokens_by_id(client, owner, workspace))[token["id"]]

    assert (token["name"], token["purpose"]) == ("Onboarding", "onboarding")
    assert token["expires_at"] == token["enroll_until"]
    assert token["all_playbooks"] is True
    assert listed["expires_at"] is None
    assert late == 401
    assert pulled == 200
    assert beat.status_code == 204
    assert listed["enrollments_left"] == 4
    assert listed["revoked_at"] is None


async def test_concurrent_enrolments_spend_the_last_one_once(
    client: httpx.AsyncClient, migrated_url: str
) -> None:
    owner = await sign_in(client)
    workspace = await personal_of(client, owner)
    token = await onboarding_token(client, owner, workspace)
    await sql(
        migrated_url, f"UPDATE machine_tokens SET enrollments_left = 1 WHERE id = {token['id']}"
    )

    answers = await asyncio.gather(
        *(enrol_status(client, token["token"], f"racer-{n}") for n in range(6))
    )
    enrolled = await sql(
        migrated_url, f"SELECT count(*) FROM machines WHERE token_id = {token['id']}"
    )
    left = await sql(
        migrated_url, f"SELECT enrollments_left FROM machine_tokens WHERE id = {token['id']}"
    )

    assert sorted(answers) == [201, 401, 401, 401, 401, 401]
    assert enrolled == [(1,)]
    assert left == [(0,)]


async def test_a_spend_racing_one_in_flight_waits_for_it_and_then_refuses(
    client: httpx.AsyncClient, migrated_url: str
) -> None:
    """The interleaving a request race only sometimes produces, forced: the second spend starts
    while the first is uncommitted, so a read-then-write would see one left and spend it twice."""
    owner = await sign_in(client)
    workspace = await personal_of(client, owner)
    token = await onboarding_token(client, owner, workspace)
    await sql(
        migrated_url, f"UPDATE machine_tokens SET enrollments_left = 1 WHERE id = {token['id']}"
    )
    engine = create_async_engine(migrated_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with sessions() as first, sessions() as second:
            first_spent = await SqlAlchemyMachineTokenRepository(first).spend_enrolment(token["id"])
            racing = asyncio.create_task(
                SqlAlchemyMachineTokenRepository(second).spend_enrolment(token["id"])
            )
            await asyncio.sleep(0.5)
            waited = not racing.done()
            await first.commit()
            second_spent = await racing
            await second.commit()
    finally:
        await engine.dispose()

    assert first_spent is True
    assert waited
    assert second_spent is False


async def test_a_new_mint_revokes_the_unused_token_and_keeps_the_used_one_live(
    client: httpx.AsyncClient,
) -> None:
    owner = await sign_in(client)
    workspace = await personal_of(client, owner)
    _, version = await private_playbook(client, owner)
    used = await onboarding_token(client, owner, workspace)
    machine = await enrol(client, used["token"], "first")
    unused = await onboarding_token(client, owner, workspace)

    latest = await onboarding_token(client, owner, workspace)
    listed = await tokens_by_id(client, owner, workspace)
    statuses = (
        await enrol_status(client, used["token"], "after-used"),
        await enrol_status(client, unused["token"], "after-unused"),
        await enrol_status(client, latest["token"], "after-latest"),
    )

    assert listed[used["id"]]["revoked_at"] is None
    assert listed[unused["id"]]["revoked_at"] is not None
    assert listed[latest["id"]]["revoked_at"] is None
    assert statuses == (401, 401, 201)
    assert await pull_status(client, version, machine["credential"]) == 200
    activity = await client.get(f"{WORKSPACES}/{workspace}/activity?limit=100", headers=owner)
    recorded = {
        (entry["action"], entry["details"].get("token_id")) for entry in activity.json()["items"]
    }
    assert ("machine_token.enrolment_closed", used["id"]) in recorded
    assert ("machine_token.revoked", unused["id"]) in recorded


async def test_a_token_whose_only_machine_was_revoked_counts_as_unused(
    client: httpx.AsyncClient,
) -> None:
    owner = await sign_in(client)
    workspace = await personal_of(client, owner)
    _, version = await private_playbook(client, owner)
    first = await onboarding_token(client, owner, workspace)
    machine = await enrol(client, first["token"], "gone")
    removed = await client.delete(f"/api/v1/machines/{machine['machine_id']}", headers=owner)

    await onboarding_token(client, owner, workspace)
    listed = await tokens_by_id(client, owner, workspace)

    assert removed.status_code == 204
    assert listed[first["id"]]["revoked_at"] is not None
    assert await pull_status(client, version, first["token"]) == 404


async def test_closed_onboarding_tokens_do_not_count_toward_the_limit(
    client: httpx.AsyncClient, migrated_url: str
) -> None:
    owner = await sign_in(client)
    workspace = await personal_of(client, owner)
    await manual_tokens(migrated_url, workspace, 49)
    used = await onboarding_token(client, owner, workspace)
    await enrol(client, used["token"], "kept")

    second = await client.post(f"{WORKSPACES}/{workspace}/machine-tokens/onboarding", headers=owner)
    third = await client.post(f"{WORKSPACES}/{workspace}/machine-tokens/onboarding", headers=owner)
    await manual_tokens(migrated_url, workspace, 1, start=49)
    refused = await client.post(
        f"{WORKSPACES}/{workspace}/machine-tokens/onboarding", headers=owner
    )

    assert (second.status_code, third.status_code) == (201, 201)
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "token_limit"
