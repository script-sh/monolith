from __future__ import annotations

import asyncio
import json
import uuid
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from src.app.bootstrap import create_app
from src.app.core.config.settings import AssistantSettings
from src.app.infrastructure.persistence.sqlalchemy.repositories.assistant_chats import (
    SqlAlchemyChatRepository,
)
from tests.conftest import settings_for
from tests.e2e.test_access_tokens import sql
from tests.e2e.test_assistant_gate import crew_of
from tests.e2e.test_operators import code, invoke
from tests.e2e.test_workspaces import WORKSPACES, verified

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from fastapi import FastAPI

    from tests.e2e.conftest import Mailbox
    from tests.e2e.test_assistant_gate import Crew

pytestmark = pytest.mark.integration

SESSIONS = "/api/v1/assistant/sessions"


@pytest.fixture
def app(app: FastAPI, migrated_url: str, redis_endpoint: tuple[str, int]) -> FastAPI:
    host, port = redis_endpoint
    settings = settings_for(migrated_url, redis_host=host, redis_port=port)
    return create_app(
        settings.model_copy(
            update={"assistant": AssistantSettings(_env_file=None, ASSISTANT_STREAM_SECONDS=1)}
        )
    )


def listing(workspace: str) -> str:
    return f"{WORKSPACES}/{workspace}/assistant/sessions"


async def start(
    client: httpx.AsyncClient, headers: dict[str, str], workspace: str, text: str = "hello"
) -> str:
    made = await client.post(listing(workspace), headers=headers, json={"text": text})
    assert made.status_code == 201, made.text
    identifier: str = made.json()["id"]
    return identifier


async def row(migrated_url: str, chat: str, columns: str) -> tuple[object, ...]:
    found = await sql(migrated_url, f"SELECT {columns} FROM assistant.sessions WHERE id = '{chat}'")
    return found[0]


async def part_ids(client: httpx.AsyncClient, headers: dict[str, str], chat: str) -> list[int]:
    listed = await client.get(f"{SESSIONS}/{chat}/messages", headers=headers)
    return [item["seq"] for item in listed.json()["items"]]


def appended(migrated_url: str, chat: str, workspace: str) -> Callable[[], Awaitable[int]]:
    async def write() -> int:
        seq = await sql(
            migrated_url,
            f"UPDATE assistant.sessions SET last_seq = last_seq + 1 WHERE id = '{chat}' "
            "RETURNING last_seq",
        )
        number = int(str(seq[0][0]))
        await sql(
            migrated_url,
            "INSERT INTO assistant.messages (session_id, seq, workspace_id, role, agent, kind, "
            f"body) VALUES ('{chat}', {number}, '{workspace}', 'assistant', 'fleet', 'text', "
            f'\'{{"schema": 1, "text": "part {number}"}}\')',
        )
        return number

    return write


async def test_a_chat_starts_with_its_first_message_a_queued_wakeup_and_its_allotment(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url, "viewer")
    viewer = crew.members["viewer0"].headers
    outsider = await verified(client, mailbox, "out@example.com", "outsider")

    chat = await start(client, viewer, crew.workspace, "  restart   nginx ")
    refused = await client.post(listing(crew.workspace), headers=outsider, json={"text": "hi"})
    hidden = await client.get(listing(crew.workspace), headers=outsider)
    again = await client.post(f"{SESSIONS}/{chat}/messages", headers=viewer, json={"text": "now"})
    again_too = await client.post(
        f"{SESSIONS}/{chat}/messages", headers=viewer, json={"text": "and now"}
    )
    state = await row(
        migrated_url,
        chat,
        "operator_id::text, title, state, allotment_usd, allotment_tokens, grant_usd, "
        "grant_tokens, last_seq",
    )
    wakeups = await sql(
        migrated_url, f"SELECT state FROM assistant.wakeups WHERE session_id = '{chat}'"
    )

    assert (refused.status_code, hidden.status_code) == (403, 403)
    assert (again.json(), again_too.json()) == ({"seq": 2}, {"seq": 3})
    assert state[0] == crew.operator
    assert state[1:] == ("restart nginx", "active", 1, 500000, 1, 500000, 3)
    assert wakeups == [("queued",)]
    parts = (await client.get(f"{SESSIONS}/{chat}/messages", headers=viewer)).json()["items"]
    assert [(p["seq"], p["role"], p["kind"], p["body"]["text"]) for p in parts][:1] == [
        (1, "person", "text", "restart   nginx")
    ]


async def test_a_title_is_the_first_message_cut_at_a_word_and_no_model_is_called_for_it(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden(*_: object, **__: object) -> None:
        raise AssertionError("a title must not call a model")

    monkeypatch.setattr("src.app.infrastructure.ai.model_clients.chat_model", forbidden)
    crew = await crew_of(client, mailbox, migrated_url)
    owner = crew.owner.headers

    chat = await start(client, owner, crew.workspace, "word " * 40)
    renamed = await client.patch(f"{SESSIONS}/{chat}", headers=owner, json={"title": " Mine "})
    kept = await start(client, owner, crew.workspace, "short one")
    empty = await client.patch(f"{SESSIONS}/{kept}", headers=owner, json={"title": "   "})

    title = (await client.get(f"{SESSIONS}/{kept}", headers=owner)).json()["title"]
    assert title == "short one"
    assert renamed.json()["title"] == "Mine"
    assert empty.status_code == 422
    assert (await row(migrated_url, chat, "title_set_by_person"))[0] is True
    cut = await start(client, owner, crew.workspace, "word " * 40)
    assert (await client.get(f"{SESSIONS}/{cut}", headers=owner)).json()["title"] == (
        "word " * 16
    ).strip() + "…"


async def test_nobody_but_its_person_reaches_a_chat_not_even_an_admin(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url, "editor", "editor")
    mine, other = crew.members["editor0"].headers, crew.members["editor1"].headers
    admin = crew.owner.headers
    chat = await start(client, mine, crew.workspace, "private")
    body = {"text": "x"}
    attempts = []
    for who in (admin, other):
        attempts += [
            await client.get(f"{SESSIONS}/{chat}", headers=who),
            await client.patch(f"{SESSIONS}/{chat}", headers=who, json={"title": "stolen"}),
            await client.post(f"{SESSIONS}/{chat}/messages", headers=who, json=body),
            await client.get(f"{SESSIONS}/{chat}/messages", headers=who),
            await client.get(f"{SESSIONS}/{chat}/stream", headers=who),
            await client.post(f"{SESSIONS}/{chat}/stop", headers=who),
            await client.delete(f"{SESSIONS}/{chat}", headers=who),
        ]
    listed = await client.get(listing(crew.workspace), headers=admin)

    assert {answer.status_code for answer in attempts} == {404}
    assert {answer.json()["error"]["code"] for answer in attempts} == {"chat_not_found"}
    assert listed.json() == {"items": []}
    assert await row(
        migrated_url, chat, "title, deleted_at IS NULL, stop_requested_at IS NULL"
    ) == (
        "private",
        True,
        True,
    )
    assert await part_ids(client, mine, chat) == [1]


async def test_a_person_who_left_the_workspace_loses_their_chats(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url, "editor")
    person = crew.members["editor0"]
    chat = await start(client, person.headers, crew.workspace)

    removed = await client.delete(
        f"{WORKSPACES}/{crew.workspace}/members/{person.id}", headers=crew.owner.headers
    )
    after = [
        await client.get(f"{SESSIONS}/{chat}", headers=person.headers),
        await client.post(
            f"{SESSIONS}/{chat}/messages", headers=person.headers, json={"text": "x"}
        ),
        await client.get(f"{SESSIONS}/{chat}/messages", headers=person.headers),
        await client.get(f"{SESSIONS}/{chat}/stream", headers=person.headers),
    ]
    listed = await client.get(listing(crew.workspace), headers=person.headers)

    assert removed.status_code == 204
    assert [answer.status_code for answer in after] == [404, 404, 404, 404]
    assert listed.status_code == 403


async def test_a_failure_after_the_message_leaves_neither_it_nor_a_sequence_number(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url)
    owner = crew.owner.headers
    chat = await start(client, owner, crew.workspace)
    await sql(
        migrated_url,
        "CREATE FUNCTION assistant.refuse_wakeup() RETURNS trigger LANGUAGE plpgsql AS "
        "$$ BEGIN RAISE EXCEPTION 'no wakeup'; END $$",
    )
    await sql(
        migrated_url,
        "CREATE TRIGGER refuse BEFORE INSERT ON assistant.wakeups "
        "FOR EACH ROW EXECUTE FUNCTION assistant.refuse_wakeup()",
    )
    await sql(
        migrated_url, f"UPDATE assistant.wakeups SET state = 'done' WHERE session_id = '{chat}'"
    )
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="https://testserver",
        ) as quiet:
            failed = await quiet.post(
                f"{SESSIONS}/{chat}/messages", headers=owner, json={"text": "lost"}
            )
    finally:
        await sql(migrated_url, "DROP TRIGGER refuse ON assistant.wakeups")
        await sql(migrated_url, "DROP FUNCTION assistant.refuse_wakeup()")

    assert failed.status_code == 500
    assert await part_ids(client, owner, chat) == [1]
    assert (await row(migrated_url, chat, "last_seq"))[0] == 1
    assert await sql(
        migrated_url,
        f"SELECT count(*) FROM assistant.wakeups WHERE session_id = '{chat}' AND state = 'queued'",
    ) == [(0,)]


async def test_a_message_to_a_paused_chat_continues_it_once_under_two_concurrent_posts(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    crew = await crew_of(client, mailbox, migrated_url)
    owner = crew.owner.headers
    chat = await start(client, owner, crew.workspace)
    await sql(
        migrated_url,
        "UPDATE assistant.sessions SET state = 'paused', pause_reason = 'session_cap', "
        "paused_at_seq = last_seq, spent_usd = 0.9, spent_input_tokens = 100, "
        "spent_output_tokens = 50, stop_requested_at = now() "
        f"WHERE id = '{chat}'",
    )
    outcomes: list[bool] = []
    original = SqlAlchemyChatRepository.continue_paused

    async def counted(self: SqlAlchemyChatRepository, session_id: Any) -> bool:
        resumed = await original(self, session_id)
        outcomes.append(resumed)
        return resumed

    monkeypatch.setattr(SqlAlchemyChatRepository, "continue_paused", counted)

    holder = create_async_engine(migrated_url)
    async with holder.begin() as connection:
        await connection.execute(
            text(f"SELECT 1 FROM assistant.sessions WHERE id = '{chat}' FOR UPDATE")
        )
        posting = asyncio.gather(
            client.post(f"{SESSIONS}/{chat}/messages", headers=owner, json={"text": "go on"}),
            client.post(f"{SESSIONS}/{chat}/messages", headers=owner, json={"text": "please"}),
        )
        await asyncio.sleep(0.7)
    first, second = await posting
    await holder.dispose()

    assert sorted([first.json()["seq"], second.json()["seq"]]) == [2, 3]
    assert outcomes == [True]
    state = await row(
        migrated_url,
        chat,
        "state, pause_reason, paused_at_seq, allotment_usd, allotment_tokens, "
        "stop_requested_at IS NULL",
    )
    assert state[:3] == ("active", None, None)
    assert float(str(state[3])) == pytest.approx(1.9)
    assert state[4:] == (500150, True)
    queued = await sql(
        migrated_url,
        f"SELECT count(*) FROM assistant.wakeups WHERE session_id = '{chat}' AND state = 'queued'",
    )
    assert queued == [(1,)]


async def test_stop_holds_until_the_persons_next_message_and_an_ended_chat_takes_none(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url)
    owner = crew.owner.headers
    chat = await start(client, owner, crew.workspace)

    stopped = await client.post(f"{SESSIONS}/{chat}/stop", headers=owner)
    marked = (await row(migrated_url, chat, "stop_requested_at IS NOT NULL"))[0]
    await client.post(f"{SESSIONS}/{chat}/messages", headers=owner, json={"text": "again"})
    released = (await row(migrated_url, chat, "stop_requested_at IS NULL"))[0]
    await sql(migrated_url, f"UPDATE assistant.sessions SET state = 'ended' WHERE id = '{chat}'")
    ended = await client.post(f"{SESSIONS}/{chat}/messages", headers=owner, json={"text": "x"})

    assert stopped.status_code == 202
    assert (marked, released) == (True, True)
    assert (ended.status_code, ended.json()["error"]["code"]) == (409, "session_ended")


async def test_a_message_can_carry_the_page_it_was_sent_from_only_as_an_allowed_destination(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url)
    owner = crew.owner.headers
    chat = await start(client, owner, crew.workspace)
    context = {"destination": "workspace_settings", "params": {"tab": "operators"}}

    kept = await client.post(
        f"{SESSIONS}/{chat}/messages", headers=owner, json={"text": "here", "context": context}
    )
    refused = await client.post(
        f"{SESSIONS}/{chat}/messages",
        headers=owner,
        json={"text": "here", "context": {"destination": "https://x.example", "params": {}}},
    )

    parts = (await client.get(f"{SESSIONS}/{chat}/messages", headers=owner)).json()["items"]
    assert kept.status_code == 202
    assert refused.status_code == 422
    assert parts[1]["body"]["context"] == context
    assert len(parts) == 2


def frames(body: str) -> list[tuple[int, dict[str, Any]]]:
    found = []
    for block in body.split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if lines.get("event") == "part":
            found.append((int(lines["id"]), json.loads(lines["data"])))
    return found


async def test_a_reconnect_with_the_last_id_replays_each_part_once_and_in_order(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url)
    owner = crew.owner.headers
    chat = await start(client, owner, crew.workspace)
    write = appended(migrated_url, chat, crew.workspace)
    for _ in range(3):
        await write()

    first = await client.get(f"{SESSIONS}/{chat}/stream", headers=owner)
    for _ in range(2):
        await write()
    resumed = await client.get(
        f"{SESSIONS}/{chat}/stream?after=0", headers=owner | {"Last-Event-ID": "2"}
    )
    paged = await client.get(f"{SESSIONS}/{chat}/messages?after=4&limit=1", headers=owner)

    assert first.headers["content-type"].startswith("text/event-stream")
    assert [seq for seq, _ in frames(first.text)] == [1, 2, 3, 4]
    assert [seq for seq, _ in frames(resumed.text)] == [3, 4, 5, 6]
    assert [seq for seq, _ in frames(first.text) if seq <= 2] + [
        seq for seq, _ in frames(resumed.text)
    ] == [1, 2, 3, 4, 5, 6]
    assert [item["seq"] for item in paged.json()["items"]] == [5]
    assert frames(first.text)[1][1]["body"]["text"] == "part 2"


async def test_a_stream_closes_when_its_chat_is_deleted_or_its_person_leaves(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url, "editor")
    person = crew.members["editor0"]
    chat = await start(client, person.headers, crew.workspace)

    async def follow() -> httpx.Response:
        return await client.get(f"{SESSIONS}/{chat}/stream?after=1", headers=person.headers)

    streaming = asyncio.create_task(follow())
    await asyncio.sleep(0.2)
    await client.delete(
        f"{WORKSPACES}/{crew.workspace}/members/{person.id}", headers=crew.owner.headers
    )
    await appended(migrated_url, chat, crew.workspace)()
    answer = await asyncio.wait_for(streaming, timeout=4)

    assert answer.status_code == 200
    assert frames(answer.text) == []


async def test_deleting_a_chat_keeps_the_audit_rows_and_the_operator_gate_refuses_it(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew: Crew = await crew_of(client, mailbox, migrated_url)
    owner = crew.owner.headers
    chat = await start(client, owner, crew.workspace)
    session = uuid.UUID(chat)
    await sql(
        migrated_url,
        f"UPDATE assistant.wakeups SET state = 'running', lease_token = '{chat}', "
        f"lease_until = now() + interval '1 hour' WHERE session_id = '{chat}'",
    )
    before = await invoke(app, crew.key, "list_modules", session_id=session)

    deleted = await client.delete(f"{SESSIONS}/{chat}", headers=owner)
    after = await invoke(app, crew.key, "list_modules", session_id=session)
    gone = await client.get(f"{SESSIONS}/{chat}", headers=owner)
    listed = await client.get(listing(crew.workspace), headers=owner)
    events = await sql(
        migrated_url,
        f"SELECT outcome FROM operator_events WHERE operator_id = '{crew.operator}' "
        f"AND session_id = '{chat}' ORDER BY created_at",
    )
    wakeups = await sql(
        migrated_url, f"SELECT state FROM assistant.wakeups WHERE session_id = '{chat}'"
    )

    assert before.ok
    assert deleted.status_code == 204
    assert code(after) == "session_required"
    assert gone.status_code == 404
    assert listed.json() == {"items": []}
    assert events[0] == ("ok",)
    assert wakeups == [("done",)]
    assert (await row(migrated_url, chat, "state, deleted_at IS NOT NULL"))[:2] == ("ended", True)
    again = await client.delete(f"{SESSIONS}/{chat}", headers=owner)
    assert again.status_code == 404


async def test_the_twenty_first_message_in_a_minute_is_throttled(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url)
    owner = crew.owner.headers
    chat = await start(client, owner, crew.workspace)

    answers = [
        await client.post(f"{SESSIONS}/{chat}/messages", headers=owner, json={"text": str(n)})
        for n in range(20)
    ]

    assert [a.status_code for a in answers[:19]] == [202] * 19
    last = answers[19]
    assert last.status_code == 429
    assert last.json()["error"]["code"] == "assistant_rate_limited"
    assert int(last.headers["Retry-After"]) > 0


async def test_a_turn_merges_only_messages_with_the_same_mode_targets_and_model(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url)
    owner = crew.owner.headers
    chat = await start(client, owner, crew.workspace)
    messages = f"{SESSIONS}/{chat}/messages"

    refused = [
        await client.post(messages, headers=owner, json=body)
        for body in (
            {"text": "go", "mode": "auto"},
            {"text": "go", "targets": ["alpine"]},
            {"text": "go", "mode": "playbook", "targets": ["alpine", "alpine"]},
        )
    ]
    for body in (
        {"text": "two"},
        {"text": "three", "mode": "playbook", "targets": ["alpine", "ubuntu"]},
        {"text": "four", "mode": "playbook", "targets": ["ubuntu", "alpine"]},
        {"text": "five", "mode": "playbook"},
        {"text": "six", "mode": "ask"},
        {"text": "seven", "mode": "ask", "model": {"platform": True}},
        {"text": "eight", "mode": "ask", "model": {"platform": True}},
    ):
        posted = await client.post(messages, headers=owner, json=body)
        assert posted.status_code == 202, posted.text
    wakeups = await sql(
        migrated_url,
        "SELECT first_message_seq, message_seq FROM assistant.wakeups "
        f"WHERE session_id = '{chat}' ORDER BY message_seq",
    )
    stored = await sql(
        migrated_url,
        f"SELECT body -> 'targets' FROM assistant.messages WHERE session_id = '{chat}' AND seq = 3",
    )

    assert [(r.status_code, r.json()["error"]["code"]) for r in refused] == [
        (422, "assistant_mode_unavailable"),
        (422, "assistant_targets_need_playbook"),
        (422, "validation_error"),
    ]
    assert wakeups == [(1, 2), (3, 4), (5, 5), (6, 6), (7, 8)]
    assert stored == [(["ubuntu", "alpine"],)]
