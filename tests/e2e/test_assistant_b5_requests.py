from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

import pytest

from tests.e2e.test_access_tokens import sql
from tests.e2e.test_assistant_gate import REQUESTS, Crew, chat, crew_of, lease_turn, listed
from tests.e2e.test_fleet import enrol
from tests.e2e.test_machines import machine_token
from tests.e2e.test_operators import code, invoke
from tests.e2e.test_propose_playbook import outbox, subscribe
from tests.e2e.test_pull import package
from tests.e2e.test_workspaces import WORKSPACES, team_playbook

if TYPE_CHECKING:
    import httpx
    from fastapi import FastAPI

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

SECRET = "the db password is hunter2"


async def opened(
    app: FastAPI,
    crew: Crew,
    playbook: str,
    session: uuid.UUID,
    steps: list[dict[str, Any]],
    *,
    lease: uuid.UUID | None = None,
    **extra: Any,
) -> str:
    result = await invoke(
        app,
        crew.key,
        "open_change_request",
        {"playbook_id": playbook, "steps": steps, "rationale": SECRET, **extra},
        session_id=session,
        lease_token=lease,
    )
    assert result.ok, result.error
    assert result.output is not None
    return str(result.output["change_request_id"])


async def test_a_pending_assistant_request_is_hidden_from_members_and_its_rationale_is_not_sent(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url, "editor", "viewer")
    alice, viewer = crew.members["editor0"], crew.members["viewer1"]
    await subscribe(client, crew.owner.headers, crew.workspace)
    playbook, _ = await team_playbook(client, crew.owner.headers, crew.workspace, private=False)
    as_alice = await chat(migrated_url, crew.workspace, alice.id, crew.operator)
    request_id = await opened(app, crew, playbook, as_alice, [package("nginx"), package("jq")])
    inbox = f"{WORKSPACES}/{crew.workspace}/change-requests"

    def ids(page: httpx.Response) -> list[str]:
        return [item["id"] for item in page.json()["items"]]

    hidden = await client.get(inbox, headers=viewer.headers)
    hidden_one = await client.get(f"{REQUESTS}/{request_id}", headers=viewer.headers)
    for_alice = await client.get(inbox, headers=alice.headers)
    for_owner = await client.get(inbox, headers=crew.owner.headers)
    rejected = await client.post(f"{REQUESTS}/{request_id}/reject", headers=crew.owner.headers)
    after = await client.get(f"{REQUESTS}/{request_id}", headers=viewer.headers)

    assert ids(hidden) == []
    assert hidden.json()["total"] == 0
    assert hidden_one.status_code == 404
    assert ids(for_alice) == [request_id]
    assert ids(for_owner) == [request_id]
    assert rejected.status_code == 200, rejected.text
    assert after.status_code == 200
    events = await outbox(migrated_url)
    assert events[0]["event"] == "change_request.opened"
    assert "rationale" not in events[0]
    assert SECRET not in repr(events)


async def test_an_admins_chat_neither_lists_nor_touches_another_persons_request(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url, "editor", "admin")
    alice, admin = crew.members["editor0"], crew.members["admin1"]
    playbook, _ = await team_playbook(client, crew.owner.headers, crew.workspace, private=True)
    as_alice = await chat(migrated_url, crew.workspace, alice.id, crew.operator)
    as_admin = await chat(migrated_url, crew.workspace, admin.id, crew.operator)
    request_id = await opened(app, crew, playbook, as_alice, [package("nginx"), package("jq")])

    listing = await invoke(app, crew.key, "list_change_requests", {}, session_id=as_admin)
    detail = await invoke(
        app, crew.key, "get_change_request", {"change_request_id": request_id}, session_id=as_admin
    )
    withdrawn = await invoke(
        app,
        crew.key,
        "withdraw_change_request",
        {"change_request_id": request_id},
        session_id=as_admin,
    )
    superseding = await invoke(
        app,
        crew.key,
        "open_change_request",
        {
            "playbook_id": playbook,
            "steps": [package("nginx"), package("git")],
            "rationale": "duplicate",
            "supersedes": request_id,
        },
        session_id=as_admin,
    )
    own = await invoke(app, crew.key, "list_change_requests", {}, session_id=as_alice)

    assert listing.output == {"change_requests": []}
    assert code(detail) == "not_found"
    assert code(withdrawn) == "out_of_scope"
    assert code(superseding) == "out_of_scope"
    assert own.output is not None
    assert [item["id"] for item in own.output["change_requests"]] == [request_id]
    assert await sql(
        migrated_url, f"SELECT state FROM change_requests WHERE id = '{request_id}'"
    ) == [("pending",)]


async def test_a_risky_assistant_request_needs_its_phrase_typed_to_be_approved(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url, "editor")
    alice = crew.members["editor0"]
    playbook, _ = await team_playbook(client, crew.owner.headers, crew.workspace, private=True)
    as_alice = await chat(migrated_url, crew.workspace, alice.id, crew.operator)
    steps = [package("nginx"), {"payload": {"module": "user", "name": "deploy"}}]
    request_id = await opened(app, crew, playbook, as_alice, steps)
    approve = f"{REQUESTS}/{request_id}/approve"

    shown = await client.get(f"{REQUESTS}/{request_id}", headers=crew.owner.headers)
    bare = await client.post(approve, headers=crew.owner.headers)
    wrong = await client.post(approve, headers=crew.owner.headers, json={"confirm": "yes"})
    typed = await client.post(approve, headers=crew.owner.headers, json={"confirm": " nginx "})

    assert shown.json()["confirm_phrase"] == "Nginx"
    assert bare.status_code == 409
    assert bare.json()["error"]["code"] == "confirmation_required"
    assert bare.json()["error"]["details"] == {"expected": "Nginx"}
    assert wrong.status_code == 409
    assert typed.status_code == 200, typed.text
    assert typed.json()["state"] == "approved"
    assert typed.json()["confirm_phrase"] is None


async def test_a_request_records_what_its_turn_read_from_machines_and_not_an_earlier_turn(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url, "editor")
    alice = crew.members["editor0"]
    token = await machine_token(client, crew.owner.headers, crew.workspace)
    web = await enrol(client, token["token"], "web-3")
    db = await enrol(client, token["token"], "db-1")
    playbook, _ = await team_playbook(client, crew.owner.headers, crew.workspace, private=True)
    session = await chat(migrated_url, crew.workspace, alice.id, crew.operator)

    earlier = await invoke(
        app, crew.key, "get_machine", {"machine_id": db["machine_id"]}, session_id=session
    )
    await sql(
        migrated_url,
        f"UPDATE assistant.wakeups SET state = 'done', lease_token = NULL WHERE session_id = "
        f"'{session}'",
    )
    lease = await lease_turn(
        migrated_url,
        session,
        crew.workspace,
        alice.id,
        token=uuid.uuid4(),
        created="clock_timestamp()",
    )
    read = await invoke(
        app,
        crew.key,
        "get_machine",
        {"machine_id": web["machine_id"]},
        session_id=session,
        lease_token=lease,
    )
    missed = await invoke(
        app,
        crew.key,
        "get_machine",
        {"machine_id": str(uuid.uuid4())},
        session_id=session,
        lease_token=lease,
    )
    request_id = await opened(
        app, crew, playbook, session, [package("nginx"), package("jq")], lease=lease
    )
    shown = await client.get(f"{REQUESTS}/{request_id}", headers=crew.owner.headers)
    by_hand = (
        await client.get(
            f"{WORKSPACES}/{crew.workspace}/change-requests", headers=crew.owner.headers
        )
    ).json()["items"]

    assert earlier.ok and read.ok
    assert code(missed) == "not_found"
    assert shown.json()["provenance"] == {
        "capabilities": ["get_machine"],
        "machines": [{"id": web["machine_id"], "name": "web-3"}],
        "more_machines": 0,
    }
    assert by_hand[0]["provenance"]["machines"][0]["name"] == "web-3"


async def test_the_assistant_key_needs_the_lease_of_a_running_turn_of_that_chat(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url, "editor")
    alice = crew.members["editor0"]
    session = await chat(migrated_url, crew.workspace, alice.id, crew.operator)
    other = await chat(migrated_url, crew.workspace, crew.owner.id, crew.operator)
    lapsed = uuid.uuid4()
    await sql(
        migrated_url,
        f"UPDATE assistant.wakeups SET lease_token = '{lapsed}', lease_until = now() - "
        f"interval '1 second' WHERE session_id = '{other}'",
    )

    guessed = await invoke(
        app, crew.key, "list_modules", session_id=session, lease_token=uuid.uuid4()
    )
    borrowed = await invoke(app, crew.key, "list_modules", session_id=session, lease_token=other)
    expired = await invoke(app, crew.key, "list_modules", session_id=other, lease_token=lapsed)
    held = await invoke(app, crew.key, "list_modules", session_id=session, lease_token=session)

    assert code(guessed) == "session_required"
    assert code(borrowed) == "session_required"
    assert code(expired) == "session_required"
    assert held.ok, held.error
    assert await listed(app, crew.key, session, uuid.uuid4()) == set()
    assert "list_modules" in await listed(app, crew.key, session)


async def test_admins_set_each_persons_cap_and_see_who_spent_what(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url, "editor")
    path = f"{WORKSPACES}/{crew.workspace}/ai/person-limit"

    default = await client.get(path, headers=crew.owner.headers)
    by_editor = await client.put(
        path, headers=crew.members["editor0"].headers, json={"daily_usd": "100"}
    )
    fractional = await client.put(path, headers=crew.owner.headers, json={"daily_usd": "0.001"})
    saved = await client.put(path, headers=crew.owner.headers, json={"daily_usd": "2.50"})
    off = await client.put(path, headers=crew.owner.headers, json={"daily_usd": "0"})
    usage = await client.get(f"{WORKSPACES}/{crew.workspace}/ai/usage", headers=crew.owner.headers)

    assert default.json() == {"daily_usd": "5.00"}
    assert by_editor.status_code == 403
    assert fractional.status_code == 422
    assert saved.json() == {"daily_usd": "2.50"}
    assert off.json() == {"daily_usd": "0"}
    assert usage.json()["people"] == []


async def test_the_operator_page_counts_ids_a_chats_model_made_up(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url)
    session = await chat(migrated_url, crew.workspace, crew.owner.id, crew.operator)
    for seq in (1, 2):
        await sql(
            migrated_url,
            "INSERT INTO assistant.messages (session_id, seq, workspace_id, role, kind, body) "
            f"VALUES ('{session}', {seq}, '{crew.workspace}', 'assistant', 'tool', "
            '\'{"capability": "show", "outcome": "refused", "code": "id_not_seen"}\')',
        )

    page = await client.get(f"/api/v1/operators/{crew.operator}/events", headers=crew.owner.headers)

    assert page.json()["chats"] == [{"session_id": str(session), "id_not_seen": 2}]
