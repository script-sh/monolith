"""A rejected version is never signed, whichever way a reject and a signing transition interleave
(SIGNING_V2 A-r3-1). One transaction is held open by hand at the point that matters while the other
runs through the API and has to wait for it."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.e2e.test_access_tokens import sql
from tests.e2e.test_assistant_operator import personal_of
from tests.e2e.test_four_eyes import decide, four_eyes, two_admins
from tests.e2e.test_pull import PLAYBOOKS
from tests.e2e.test_workspaces import team_playbook

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Coroutine
    from typing import Any

    import httpx
    from sqlalchemy.ext.asyncio import AsyncConnection

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

WAIT_SECONDS = 10.0


@pytest.fixture
async def rival(migrated_url: str) -> AsyncIterator[AsyncConnection]:
    engine = create_async_engine(migrated_url)
    try:
        async with engine.connect() as connection:
            yield connection
    finally:
        await engine.dispose()


async def _blocked(migrated_url: str) -> None:
    for _ in range(int(WAIT_SECONDS / 0.05)):
        waiting = await sql(migrated_url, "SELECT count(*) FROM pg_locks WHERE NOT granted")
        if waiting[0][0]:
            return
        await asyncio.sleep(0.05)
    raise AssertionError("the request never waited for the held transaction")


async def _while_held(
    rival: AsyncConnection,
    migrated_url: str,
    held: list[str],
    request: Callable[[], Coroutine[Any, Any, httpx.Response]],
) -> httpx.Response:
    async with rival.begin():
        for statement in held:
            await rival.execute(text(statement))
        pending = asyncio.create_task(request())
        await _blocked(migrated_url)
    return await asyncio.wait_for(pending, WAIT_SECONDS)


async def _state(migrated_url: str, version_id: str) -> tuple[object, ...]:
    rows = await sql(
        migrated_url,
        "SELECT a.state, s.version_id IS NOT NULL FROM version_approvals a "
        f"LEFT JOIN version_signatures s USING (version_id) WHERE a.version_id = '{version_id}'",
    )
    return rows[0]


def _approve_and_sign(version_id: str) -> list[str]:
    return [
        f"UPDATE version_approvals SET state = 'approved' WHERE version_id = '{version_id}'",
        "INSERT INTO version_signatures (version_id, key_id, signature) "
        f"VALUES ('{version_id}', '0000000000000000', 'held')",
    ]


def _reject(version_id: str) -> str:
    return f"UPDATE version_approvals SET state = 'rejected' WHERE version_id = '{version_id}'"


def _lock(playbook_id: str) -> str:
    return f"SELECT id FROM playbooks WHERE id = '{playbook_id}' FOR UPDATE"


async def test_switching_four_eyes_off_skips_a_row_a_reject_holds(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str, rival: AsyncConnection
) -> None:
    owner, _, team = await two_admins(client, mailbox)
    _, version_id = await team_playbook(client, owner, team, private=False)

    switched = await _while_held(
        rival,
        migrated_url,
        [_reject(version_id)],
        lambda: four_eyes(client, owner, team, on=False),
    )

    assert switched.status_code == 200, switched.text
    assert await _state(migrated_url, version_id) == ("rejected", False)


async def test_a_reject_behind_four_eyes_off_finds_nothing_pending(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str, rival: AsyncConnection
) -> None:
    owner, admin, team = await two_admins(client, mailbox)
    _, version_id = await team_playbook(client, owner, team, private=False)

    refused = await _while_held(
        rival,
        migrated_url,
        _approve_and_sign(version_id),
        lambda: decide(client, admin, version_id, "reject"),
    )

    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "not_pending")
    assert await _state(migrated_url, version_id) == ("approved", True)


async def test_a_reject_behind_a_move_waits_for_the_playbook_and_sees_the_signature(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str, rival: AsyncConnection
) -> None:
    owner, admin, team = await two_admins(client, mailbox)
    playbook_id, version_id = await team_playbook(client, owner, team, private=False)

    refused = await _while_held(
        rival,
        migrated_url,
        [_lock(playbook_id), *_approve_and_sign(version_id)],
        lambda: decide(client, admin, version_id, "reject"),
    )

    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "version_signed")
    assert await _state(migrated_url, version_id) == ("approved", True)


async def test_a_move_behind_a_reject_signs_nothing(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str, rival: AsyncConnection
) -> None:
    owner, _, team = await two_admins(client, mailbox)
    playbook_id, version_id = await team_playbook(client, owner, team, private=False)
    personal = await personal_of(client, owner)

    moved = await _while_held(
        rival,
        migrated_url,
        [_lock(playbook_id), _reject(version_id)],
        lambda: client.post(
            f"{PLAYBOOKS}/{playbook_id}/move", headers=owner, json={"workspace_id": personal}
        ),
    )

    assert moved.status_code == 200, moved.text
    assert await _state(migrated_url, version_id) == ("rejected", False)
