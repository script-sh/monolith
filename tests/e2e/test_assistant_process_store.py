from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from src.app.assistant.app import open_pool
from src.app.assistant.store import ChatGoneError, LeaseLostError, Store
from src.app.assistant.worker import Worker
from tests.assistant_process_doubles import process_settings_for
from tests.e2e.test_access_tokens import sql
from tests.e2e.test_assistant_chats import SESSIONS, start
from tests.e2e.test_assistant_gate import crew_of
from tests.e2e.test_operators import invoke

if TYPE_CHECKING:
    import httpx
    from fastapi import FastAPI

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration
pytest_plugins = ["tests.assistant_process_doubles"]

LEASE = 120


class Announced:
    def __init__(self) -> None:
        self.chats: list[uuid.UUID] = []

    async def announce(self, session_id: uuid.UUID) -> None:
        self.chats.append(session_id)


async def state_of(url: str, wakeup: uuid.UUID) -> tuple[object, ...]:
    return (await sql(url, f"SELECT state, attempts FROM assistant.wakeups WHERE id = '{wakeup}'"))[
        0
    ]


async def lapse(url: str, wakeup: uuid.UUID) -> None:
    await sql(
        url,
        "UPDATE assistant.wakeups SET lease_until = now() - interval '1 second' "
        f"WHERE id = '{wakeup}'",
    )


async def test_one_person_holds_one_slot_while_another_persons_chat_runs(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str, process_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url, "editor")
    first = await start(client, crew.owner.headers, crew.workspace)
    second = await start(client, crew.owner.headers, crew.workspace)
    other = await start(client, crew.members["editor0"].headers, crew.workspace)

    async with open_pool(process_settings_for(process_url)) as pool:
        store = Store(pool)
        one = await store.claim(1, LEASE)
        two = await store.claim(1, LEASE)
        none = await store.claim(1, LEASE)
        assert one is not None
        await store.finish(one)
        three = await store.claim(1, LEASE)

    assert two is not None and three is not None
    assert str(one.session_id) == first
    assert str(two.session_id) == other
    assert none is None
    assert str(three.session_id) == second


async def test_a_lapsed_lease_is_requeued_once_and_the_old_turn_writes_nothing_more(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str, process_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url)
    await start(client, crew.owner.headers, crew.workspace)

    async with open_pool(process_settings_for(process_url)) as pool:
        store = Store(pool)
        first = await store.claim(1, LEASE)
        assert first is not None
        await lapse(migrated_url, first.wakeup_id)
        reaped = await store.reap()
        second = await store.claim(1, LEASE)
        assert second is not None
        third = await store.claim(1, LEASE)
        with pytest.raises(LeaseLostError):
            await store.write_part(first, uuid.uuid4(), "supervisor", "text", {"text": "late"})
        written = await store.write_part(second, uuid.uuid4(), "supervisor", "text", {"text": "x"})

    assert (reaped.requeued, reaped.done, reaped.dead) == (1, 0, 0)
    assert second.wakeup_id == first.wakeup_id and second.token != first.token
    assert third is None
    assert written == 2


async def test_a_lapsed_message_wakeup_is_requeued_even_with_a_later_one_queued(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str, process_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url)
    chat = await start(client, crew.owner.headers, crew.workspace)

    async with open_pool(process_settings_for(process_url)) as pool:
        store = Store(pool)
        running = await store.claim(1, LEASE)
        assert running is not None
        await client.post(
            f"{SESSIONS}/{chat}/messages", headers=crew.owner.headers, json={"text": "again"}
        )
        await lapse(migrated_url, running.wakeup_id)
        reaped = await store.reap()

    queued = await sql(
        migrated_url,
        f"SELECT count(*) FROM assistant.wakeups WHERE state = 'queued' AND session_id = '{chat}'",
    )
    assert running.message_seq is not None
    assert (reaped.requeued, reaped.done) == (1, 0)
    assert (await state_of(migrated_url, running.wakeup_id))[0] == "queued"
    assert queued == [(2,)]


async def test_a_wakeup_that_lapses_three_times_dies_and_pauses_the_chat(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str, process_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url)
    chat = await start(client, crew.owner.headers, crew.workspace)

    async with open_pool(process_settings_for(process_url)) as pool:
        store = Store(pool)
        for _ in range(3):
            lease = await store.claim(1, LEASE)
            assert lease is not None
            await lapse(migrated_url, lease.wakeup_id)
            reaped = await store.reap()

    paused = await sql(
        migrated_url, f"SELECT state, pause_reason FROM assistant.sessions WHERE id = '{chat}'"
    )
    assert (reaped.dead, reaped.requeued) == (1, 0)
    assert lease is not None
    assert (await state_of(migrated_url, lease.wakeup_id)) == ("dead", 3)
    assert paused == [("paused", "failed")]


async def test_a_failed_pause_writes_one_part_and_announces_it_but_a_deleted_chat_gets_none(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str, process_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url)
    live = await start(client, crew.owner.headers, crew.workspace)
    gone = await start(client, crew.owner.headers, crew.workspace)
    announced = Announced()

    async with open_pool(process_settings_for(process_url)) as pool:
        store = Store(pool)
        worker = Worker(
            process_settings_for(process_url),
            store,
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            announced,  # type: ignore[arg-type]
        )
        for attempt in range(3):
            leases = [await store.claim(2, LEASE), await store.claim(2, LEASE)]
            assert all(lease is not None for lease in leases)
            if attempt == 2:
                await client.delete(f"{SESSIONS}/{gone}", headers=crew.owner.headers)
            for lease in leases:
                assert lease is not None
                await lapse(migrated_url, lease.wakeup_id)
            await worker.sweep()

    written = await sql(
        migrated_url,
        "SELECT session_id::text, role, agent, turn_id, kind, body, answers_seq"
        f" FROM assistant.messages WHERE session_id IN ('{live}', '{gone}')"
        " AND kind = 'paused'",
    )
    state = await sql(
        migrated_url, f"SELECT state, pause_reason FROM assistant.sessions WHERE id = '{live}'"
    )
    assert state == [("paused", "failed")]
    assert written == [
        (live, "assistant", None, None, "paused", {"schema": 1, "reason": "failed"}, 1)
    ]
    assert announced.chats == [uuid.UUID(live)]


async def test_a_deleted_chat_aborts_later_writes_and_the_process_never_resurrects_it(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str, process_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url)
    chat = await start(client, crew.owner.headers, crew.workspace)

    async with open_pool(process_settings_for(process_url)) as pool:
        store = Store(pool)
        lease = await store.claim(1, LEASE)
        assert lease is not None
        await store.write_part(lease, uuid.uuid4(), "supervisor", "text", {"text": "one"})
        await client.delete(f"{SESSIONS}/{chat}", headers=crew.owner.headers)
        with pytest.raises((ChatGoneError, LeaseLostError)):
            await store.write_part(lease, uuid.uuid4(), "supervisor", "text", {"text": "two"})

    count = await sql(
        migrated_url, f"SELECT count(*) FROM assistant.messages WHERE session_id = '{chat}'"
    )
    assert count == [(2,)]


async def test_retention_drops_old_and_deleted_chats_with_their_checkpoints_and_keeps_audit_rows(
    app: FastAPI,
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    process_url: str,
) -> None:
    crew = await crew_of(client, mailbox, migrated_url)
    old, recent, deleted = [
        await start(client, crew.owner.headers, crew.workspace) for _ in range(3)
    ]
    orphan = str(uuid.uuid4())
    await sql(
        migrated_url,
        f"UPDATE assistant.wakeups SET state = 'running', lease_token = '{old}', "
        f"lease_until = now() + interval '1 hour' WHERE session_id = '{old}'",
    )
    audited = await invoke(app, crew.key, "list_modules", session_id=uuid.UUID(old))
    assert audited.ok
    await sql(
        migrated_url,
        "UPDATE assistant.sessions SET last_activity_at = now() - interval '91 days' "
        f"WHERE id = '{old}'; UPDATE assistant.sessions SET last_activity_at = "
        f"now() - interval '89 days' WHERE id = '{recent}'",
    )
    await client.delete(f"{SESSIONS}/{deleted}", headers=crew.owner.headers)
    for thread in (old, recent, deleted, orphan):
        await sql(
            migrated_url,
            "INSERT INTO assistant.checkpoints (thread_id, checkpoint_ns, checkpoint_id, "
            f"checkpoint, metadata) VALUES ('{thread}', '', '1', '{{}}', '{{}}')",
        )

    async with open_pool(process_settings_for(process_url)) as pool:
        store = Store(pool)
        threads = await store.retire(90)
        saver = AsyncPostgresSaver(pool)
        for retired in threads:
            await saver.adelete_thread(str(retired))

    chats = await sql(
        migrated_url,
        f"SELECT id::text FROM assistant.sessions WHERE workspace_id = '{crew.workspace}'",
    )
    messages = await sql(
        migrated_url,
        f"SELECT DISTINCT session_id::text FROM assistant.messages "
        f"WHERE workspace_id = '{crew.workspace}'",
    )
    checkpoints = await sql(
        migrated_url,
        "SELECT thread_id FROM assistant.checkpoints "
        f"WHERE thread_id IN ('{old}', '{recent}', '{deleted}', '{orphan}')",
    )
    events = await sql(
        migrated_url,
        f"SELECT count(*) FROM operator_events WHERE session_id = '{old}'",
    )
    assert chats == [(recent,)]
    assert messages == [(recent,)]
    assert checkpoints == [(recent,)]
    assert int(str(events[0][0])) >= 1
