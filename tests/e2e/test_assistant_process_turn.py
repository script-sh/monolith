from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, cast

import httpx
import pytest
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from redis.asyncio import Redis

from src.app.assistant import keys
from src.app.assistant.app import open_pool
from src.app.assistant.gateway import ModelGateway
from src.app.assistant.roster import ROSTER
from src.app.assistant.runner import TurnRunner
from src.app.assistant.signals import Signals
from src.app.assistant.store import Store
from src.app.assistant.worker import Worker
from src.app.mcp.app import create
from tests.assistant_process_doubles import process_settings_for
from tests.conftest import TEST_ASSISTANT_KEY
from tests.e2e.test_access_tokens import sql
from tests.e2e.test_assistant_chat_connections import OpenStream
from tests.e2e.test_assistant_chats import SESSIONS, start
from tests.e2e.test_fleet import team
from tests.e2e.test_mcp_transport import Running, mcp_settings
from tests.e2e.test_workspaces import team_playbook

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator

    from fastapi import FastAPI

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration
pytest_plugins = ["tests.assistant_process_doubles"]

Handler = Callable[[dict[str, Any], httpx.Request], Awaitable[dict[str, Any] | httpx.Response]]


class Records(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


@pytest.fixture
def logs() -> Iterator[Records]:
    handler = Records()
    root = logging.getLogger()
    previous = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        yield handler
    finally:
        root.removeHandler(handler)
        root.setLevel(previous)


@pytest.fixture
def mcp_base(app: FastAPI, migrated_url: str, redis_endpoint: tuple[str, int]) -> Iterator[str]:
    with Running(create(mcp_settings(migrated_url, redis_endpoint))) as running:
        yield running.url.removesuffix("/mcp")


def tool_call(name: str, arguments: dict[str, Any], identifier: str = "call_1") -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": identifier,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)},
            }
        ],
    }


def answer(message: dict[str, Any]) -> dict[str, Any]:
    return {"message": message, "usage": {"input_tokens": 10, "output_tokens": 5, "cost_usd": 0.0}}


def refusal(status: int, code: str) -> httpx.Response:
    return httpx.Response(status, json={"error": {"code": code, "message": code}})


@contextlib.asynccontextmanager
async def process(
    url: str,
    redis_endpoint: tuple[str, int],
    mcp_base: str,
    handler: Handler,
    seen: list[dict[str, Any]],
    **overrides: Any,
) -> AsyncIterator[None]:
    async def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(
            {
                **body,
                "authorization": request.headers["authorization"],
                "session": request.headers["x-assistant-session"],
            }
        )
        produced = await handler(body, request)
        return (
            produced if isinstance(produced, httpx.Response) else httpx.Response(200, json=produced)
        )

    settings = process_settings_for(url, MCP_INTERNAL_URL=mcp_base, **overrides)
    host, port = redis_endpoint
    signals = Signals(Redis(host=host, port=port))
    async with (
        open_pool(settings) as pool,
        httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http,
    ):
        saver = AsyncPostgresSaver(pool)
        store = Store(pool)
        gateway = ModelGateway(http, "http://gateway.test")
        runner = TurnRunner(
            settings, store, saver, gateway, signals, ROSTER, retry_delays=(0, 0, 0)
        )
        worker = Worker(settings, store, saver, runner, signals)
        serving = asyncio.create_task(worker.serve())
        try:
            yield
        finally:
            worker.stop()
            await asyncio.wait_for(serving, 15)
            await signals.close()


async def parts(
    client: httpx.AsyncClient, headers: dict[str, str], chat: str
) -> list[dict[str, Any]]:
    listed = await client.get(f"{SESSIONS}/{chat}/messages", headers=headers)
    items: list[dict[str, Any]] = listed.json()["items"]
    return items


async def until(
    client: httpx.AsyncClient, headers: dict[str, str], chat: str, kind: str, count: int = 1
) -> list[dict[str, Any]]:
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        found = await parts(client, headers, chat)
        if len([p for p in found if p["kind"] == kind]) >= count:
            return found
        await asyncio.sleep(0.2)
    raise AssertionError(f"no {kind} part arrived; saw {[p['kind'] for p in found]}")


def tool_results(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [json.loads(m["content"]) for m in messages if m.get("role") == "tool"]


async def test_a_message_reaches_the_navigator_and_its_navigate_part_is_streamed(
    app: FastAPI,
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    process_url: str,
    redis_endpoint: tuple[str, int],
    mcp_base: str,
    logs: Records,
) -> None:
    owner, workspace = await team(client, mailbox)
    playbook, _ = await team_playbook(client, owner, workspace, private=False)
    chat = await start(client, owner, workspace, "open my nginx playbook")
    seen: list[dict[str, Any]] = []

    async def script(body: dict[str, Any], _: httpx.Request) -> dict[str, Any]:
        if body["agent"] == "supervisor":
            spoken = [m["content"] for m in body["messages"] if m["role"] == "assistant"]
            if any(text.startswith("[navigator]") for text in spoken):
                return answer(tool_call("reply", {"text": ""}))
            return answer(tool_call("route", {"agent": "navigator", "task": "open the playbook"}))
        results = tool_results(body["messages"])
        if not results:
            return answer(tool_call("list_playbooks", {}))
        if len(results) == 1:
            listed = results[0]["playbooks"][0]["id"]
            arguments = {
                "destination": "playbook",
                "params": {"playbook_id": listed},
                "label": "Nginx",
            }
            return answer(tool_call("navigate", arguments, "call_2"))
        return answer({"role": "assistant", "content": "Opened it."})

    stream = OpenStream(app, f"{SESSIONS}/{chat}/stream", owner)
    streamed = ""
    try:
        async with process(migrated_url, redis_endpoint, mcp_base, script, seen):
            await until(client, owner, chat, "done")
            deadline = time.monotonic() + 15
            while '"navigate"' not in streamed and time.monotonic() < deadline:
                streamed += await stream.next_body()
    finally:
        await stream.close()

    found = await parts(client, owner, chat)
    kinds = [p["kind"] for p in found]
    navigate = next(p for p in found if p["kind"] == "navigate")
    assert kinds == ["text", "handoff", "tool", "navigate", "text", "done"]
    assert found[1]["body"]["to"] == "navigator"
    assert navigate["agent"] == "navigator"
    assert navigate["body"] == {
        "schema": 1,
        "destination": "playbook",
        "params": {"playbook_id": playbook},
        "label": "Nginx",
        "auto": True,
    }
    assert '"kind":"navigate"' in streamed.replace(" ", "")
    offered = {
        t["function"]["name"] for t in next(r for r in seen if r["agent"] == "navigator")["tools"]
    }
    roster = next(entry for entry in ROSTER if entry.name == "navigator")
    assert offered == set(roster.capabilities) | {"navigate", "show"}
    assert all(r["authorization"].startswith("Bearer ssok_") for r in seen)
    assert {r["session"] for r in seen} == {chat}
    assert await sql(
        migrated_url, f"SELECT state FROM assistant.wakeups WHERE session_id = '{chat}'"
    ) == [("done",)]

    operator, sealed = (
        await sql(
            migrated_url,
            "SELECT operator_id::text, sealed FROM assistant.operator_keys "
            f"WHERE workspace_id = '{workspace}'",
        )
    )[0]
    secret = keys.unseal(TEST_ASSISTANT_KEY, uuid.UUID(str(operator)), bytes(cast("bytes", sealed)))
    stores = await sql(
        migrated_url,
        "SELECT count(*) FROM ("
        " SELECT checkpoint::text AS v FROM assistant.checkpoints"
        " UNION ALL SELECT metadata::text FROM assistant.checkpoints"
        " UNION ALL SELECT encode(blob, 'escape') FROM assistant.checkpoint_blobs"
        " UNION ALL SELECT encode(blob, 'escape') FROM assistant.checkpoint_writes"
        f" UNION ALL SELECT body::text FROM assistant.messages WHERE workspace_id = '{workspace}'"
        f") t WHERE v LIKE '%ssok\\_%' OR v LIKE '%{secret}%'",
    )
    checkpoints = await sql(migrated_url, "SELECT count(*) FROM assistant.checkpoints")
    assert int(str(checkpoints[0][0])) >= 1
    assert stores == [(0,)]
    assert secret not in streamed and "ssok_" not in streamed
    assert [line for line in logs.lines if secret in line or "ssok_" in line] == []


async def test_a_pause_the_gateway_made_is_a_no_op_and_a_message_resumes_the_same_node(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    process_url: str,
    redis_endpoint: tuple[str, int],
    mcp_base: str,
) -> None:
    owner, workspace = await team(client, mailbox)
    chat = await start(client, owner, workspace, "hello")
    seen: list[dict[str, Any]] = []
    refused = [True]

    async def script(body: dict[str, Any], _: httpx.Request) -> dict[str, Any] | httpx.Response:
        if refused[0]:
            refused[0] = False
            await sql(
                migrated_url,
                "UPDATE assistant.sessions SET state = 'paused', pause_reason = 'session_cap', "
                f"paused_at_seq = last_seq WHERE id = '{chat}'",
            )
            return refusal(409, "session_cap")
        return answer(tool_call("reply", {"text": "Hi, how can I help?"}))

    async with process(migrated_url, redis_endpoint, mcp_base, script, seen):
        await until(client, owner, chat, "paused")
        paused = await sql(
            migrated_url, f"SELECT state, pause_reason FROM assistant.sessions WHERE id = '{chat}'"
        )
        await client.post(f"{SESSIONS}/{chat}/messages", headers=owner, json={"text": "again"})
        found = await until(client, owner, chat, "done")

    assert paused == [("paused", "session_cap")]
    assert [p["kind"] for p in found] == ["text", "paused", "text", "text", "done"]
    assert found[1]["body"] == {"schema": 1, "reason": "session_cap"}
    assert found[3]["body"]["text"] == "Hi, how can I help?"
    assert [r["agent"] for r in seen] == ["supervisor", "supervisor"]
    assert len([m for m in seen[1]["messages"] if m["role"] == "user"]) == 2


async def test_a_turn_past_its_deadline_is_paused_with_the_reason_deadline(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    process_url: str,
    redis_endpoint: tuple[str, int],
    mcp_base: str,
) -> None:
    """AV-11: a slow provider used to hold one of the platform's few turn slots for as long as
    it liked; now the turn stops at its wall clock and the chat waits for the person."""
    owner, workspace = await team(client, mailbox)
    chat = await start(client, owner, workspace, "hello")
    seen: list[dict[str, Any]] = []

    async def script(body: dict[str, Any], _: httpx.Request) -> dict[str, Any]:
        await asyncio.sleep(30)
        return answer(tool_call("reply", {"text": "too late"}))

    async with process(
        migrated_url, redis_endpoint, mcp_base, script, seen, ASSISTANT_TURN_SECONDS=1
    ):
        found = await until(client, owner, chat, "paused")
        state = await sql(
            migrated_url, f"SELECT state, pause_reason FROM assistant.sessions WHERE id = '{chat}'"
        )

    assert [p["kind"] for p in found] == ["text", "paused"]
    assert found[1]["body"] == {"schema": 1, "reason": "deadline"}
    assert state == [("paused", "deadline")]


async def test_stop_ends_the_turn_at_the_next_call_and_the_next_message_starts_a_new_one(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    process_url: str,
    redis_endpoint: tuple[str, int],
    mcp_base: str,
) -> None:
    owner, workspace = await team(client, mailbox)
    chat = await start(client, owner, workspace, "check my fleet")
    seen: list[dict[str, Any]] = []
    stopped_once: list[bool] = []

    async def script(body: dict[str, Any], _: httpx.Request) -> dict[str, Any]:
        if body["agent"] == "supervisor":
            if any(m["content"].startswith("[fleet]") for m in body["messages"][1:]):
                return answer(tool_call("reply", {"text": ""}))
            return answer(tool_call("route", {"agent": "fleet", "task": "list"}))
        if not stopped_once:
            stopped_once.append(True)
            await client.post(f"{SESSIONS}/{chat}/stop", headers=owner)
            return answer(tool_call("list_machines", {}))
        return answer({"role": "assistant", "content": "The fleet is fine."})

    async with process(migrated_url, redis_endpoint, mcp_base, script, seen):
        stopped = await until(client, owner, chat, "stopped")
        calls = len(seen)
        await asyncio.sleep(1.5)
        quiet = len(seen)
        await client.post(f"{SESSIONS}/{chat}/messages", headers=owner, json={"text": "go on"})
        resumed = await until(client, owner, chat, "done")

    assert [p["kind"] for p in stopped] == ["text", "handoff", "stopped"]
    assert calls == quiet == 2
    assert [p["kind"] for p in resumed][-3:] == ["handoff", "text", "done"]
    assert "tool" not in [p["kind"] for p in resumed]


async def test_parts_name_the_newest_message_their_turn_read_and_the_next_turn_reaches_the_new_one(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    process_url: str,
    redis_endpoint: tuple[str, int],
    mcp_base: str,
) -> None:
    owner, workspace = await team(client, mailbox)
    chat = await start(client, owner, workspace, "first")
    seen: list[dict[str, Any]] = []
    calls: list[int] = []

    async def script(body: dict[str, Any], _: httpx.Request) -> dict[str, Any]:
        calls.append(1)
        if len(calls) == 1:
            await client.post(f"{SESSIONS}/{chat}/messages", headers=owner, json={"text": "late"})
        return answer(tool_call("reply", {"text": f"answer {len(calls)}"}))

    async with process(migrated_url, redis_endpoint, mcp_base, script, seen):
        found = await until(client, owner, chat, "done", 2)

    late = next(p["seq"] for p in found if p["body"].get("text") == "late")
    first_turn, second_turn = [
        [p["answers_seq"] for p in found if p["role"] == "assistant" and p["turn_id"] == turn]
        for turn in dict.fromkeys(p["turn_id"] for p in found if p["role"] == "assistant")
    ]
    assert first_turn and second_turn
    assert all(value < late for value in first_turn)
    assert all(value == late for value in second_turn)
    assert {p["answers_seq"] for p in found if p["role"] == "person"} == {None}


async def test_a_resumed_turn_with_fresh_messages_writes_parts_with_the_new_answers_seq(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    process_url: str,
    redis_endpoint: tuple[str, int],
    mcp_base: str,
) -> None:
    owner, workspace = await team(client, mailbox)
    chat = await start(client, owner, workspace, "hello")
    seen: list[dict[str, Any]] = []
    refused = [True]

    async def script(body: dict[str, Any], _: httpx.Request) -> dict[str, Any] | httpx.Response:
        if refused[0]:
            refused[0] = False
            await sql(
                migrated_url,
                "UPDATE assistant.sessions SET state = 'paused', pause_reason = 'session_cap', "
                f"paused_at_seq = last_seq WHERE id = '{chat}'",
            )
            return refusal(409, "session_cap")
        return answer(tool_call("reply", {"text": "Hi"}))

    async with process(migrated_url, redis_endpoint, mcp_base, script, seen):
        await until(client, owner, chat, "paused")
        again = await client.post(
            f"{SESSIONS}/{chat}/messages", headers=owner, json={"text": "again"}
        )
        found = await until(client, owner, chat, "done")

    new = again.json()["seq"]
    paused = next(p for p in found if p["kind"] == "paused")
    resumed = [p for p in found if p["role"] == "assistant" and p["seq"] > new]
    assert paused["answers_seq"] < new
    assert [p["kind"] for p in resumed] == ["text", "done"]
    assert {p["answers_seq"] for p in resumed} == {new}


async def test_a_turn_that_cannot_open_its_tools_still_settles_the_message_it_never_read(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    process_url: str,
    redis_endpoint: tuple[str, int],
) -> None:
    owner, workspace = await team(client, mailbox)
    chat = await start(client, owner, workspace, "hello")

    def unreachable(*_: Any, **__: Any) -> Any:
        raise OSError

    settings = process_settings_for(migrated_url)
    host, port = redis_endpoint
    async with (
        open_pool(settings) as pool,
        httpx.AsyncClient() as http,
    ):
        store = Store(pool)
        signals = Signals(Redis(host=host, port=port))
        runner = TurnRunner(
            settings,
            store,
            AsyncPostgresSaver(pool),
            ModelGateway(http, "http://gateway.test"),
            signals,
            ROSTER,
            opener=unreachable,
        )
        lease = await store.claim(1, 120)
        assert lease is not None
        await runner.run(lease)
        await signals.close()

    found = await parts(client, owner, chat)
    assert [(p["kind"], p["answers_seq"]) for p in found] == [("text", None), ("error", 1)]
    assert found[1]["body"]["code"] == "failed"


async def test_a_reclaimed_turn_whose_graph_finished_without_done_writes_exactly_one_done(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    process_url: str,
    redis_endpoint: tuple[str, int],
    mcp_base: str,
) -> None:
    owner, workspace = await team(client, mailbox)
    chat = await start(client, owner, workspace, "hello")
    seen: list[dict[str, Any]] = []

    async def script(body: dict[str, Any], _: httpx.Request) -> dict[str, Any]:
        return answer(tool_call("reply", {"text": "Hi"}))

    async with process(migrated_url, redis_endpoint, mcp_base, script, seen):
        await until(client, owner, chat, "done")
        await sql(
            migrated_url,
            f"DELETE FROM assistant.messages WHERE session_id = '{chat}' AND kind = 'done'",
        )
        await sql(
            migrated_url,
            f"UPDATE assistant.wakeups SET state = 'queued' WHERE session_id = '{chat}'",
        )
        found = await until(client, owner, chat, "done")
        await asyncio.sleep(1.5)
        settled = await parts(client, owner, chat)

    assert [p["kind"] for p in found] == ["text", "text", "done"]
    assert [p["kind"] for p in settled] == ["text", "text", "done"]
    assert settled[-1]["answers_seq"] == 1
    assert len(seen) == 1
