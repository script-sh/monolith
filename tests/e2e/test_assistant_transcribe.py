from __future__ import annotations

import asyncio
import contextlib
import tempfile
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine

from src.app.bootstrap import create_app
from src.app.core.config.settings import AiSettings, AssistantSettings, GenerationSettings
from src.app.domain.assistant.audio import MAX_AUDIO_BYTES
from src.app.infrastructure.ai.transcriber import OpenAiTranscriber
from src.app.infrastructure.ai.transcription_probe import OpenAiTranscriptionProbe
from src.app.presentation.api.v1.dependencies.dictation import DictationSlots
from tests.conftest import settings_for
from tests.e2e.test_access_tokens import sql
from tests.e2e.test_ai_assignments import assign
from tests.e2e.test_ai_dictation_assignments import dictation_provider, transcribing
from tests.e2e.test_ai_providers import SEALING_KEY
from tests.e2e.test_fleet import team
from tests.e2e.test_workspaces import WORKSPACES, invite_and_accept, verified
from tests.webm_builder import FIXTURES, padded_to

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable, MutableMapping

    from fastapi import FastAPI

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

PATH = "/api/v1/assistant/transcribe"
SENTENCE = "dictated words"
CLIP = (FIXTURES / "chrome_like_3s.webm").read_bytes()


def settings_with(migrated_url: str, redis_endpoint: tuple[str, int], **updates: Any) -> Any:
    host, port = redis_endpoint
    base = settings_for(migrated_url, redis_host=host, redis_port=port)
    return base.model_copy(
        update={
            "ai": AiSettings(
                _env_file=None, PROVIDER_KEY=SEALING_KEY, PLATFORM_TRANSCRIBE_PROVIDER="fake"
            ),
            "generation": GenerationSettings(_env_file=None, GENERATION_PROVIDER="fake"),
            **updates,
        }
    )


@pytest.fixture
def app(app: FastAPI, migrated_url: str, redis_endpoint: tuple[str, int]) -> FastAPI:
    return create_app(settings_with(migrated_url, redis_endpoint))


@contextlib.asynccontextmanager
async def variant(
    migrated_url: str, redis_endpoint: tuple[str, int], **updates: Any
) -> AsyncIterator[FastAPI]:
    served = create_app(settings_with(migrated_url, redis_endpoint, **updates))
    async with served.router.lifespan_context(served):
        yield served


class Reply:
    def __init__(self) -> None:
        self.status = 0
        self.headers: dict[str, str] = {}
        self.body = b""

    @property
    def error(self) -> str:
        import json

        return str(json.loads(self.body)["error"]["code"])


async def asgi(
    app: FastAPI,
    receive: Callable[[], Awaitable[MutableMapping[str, Any]]],
    *,
    headers: dict[str, str],
    workspace: str | None,
) -> Reply:
    reply = Reply()

    async def send(message: MutableMapping[str, Any]) -> None:
        if message["type"] == "http.response.start":
            reply.status = message["status"]
            reply.headers = {k.decode(): v.decode() for k, v in message["headers"]}
        elif message["type"] == "http.response.body":
            reply.body += message.get("body", b"")

    query = b"" if workspace is None else f"workspace_id={workspace}".encode()
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": PATH,
        "raw_path": PATH.encode(),
        "query_string": query,
        "root_path": "",
        "headers": [(b"host", b"testserver")]
        + [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "client": ("127.0.0.1", 5000),
        "server": ("testserver", 443),
    }
    await app(scope, receive, send)
    return reply


def multipart(data: bytes, content_type: str = "audio/webm") -> tuple[bytes, str]:
    request = httpx.Request(
        "POST", "https://testserver/", files={"audio": ("clip.webm", data, content_type)}
    )
    return request.read(), request.headers["content-type"]


def refusing_to_read() -> Callable[[], Awaitable[MutableMapping[str, Any]]]:
    async def receive() -> MutableMapping[str, Any]:
        raise AssertionError("the body was read")

    return receive


def chunks(
    pieces: list[bytes], *, then_stall: bool = False, disconnect: bool = False
) -> Callable[[], Awaitable[MutableMapping[str, Any]]]:
    queue = list(pieces)

    async def receive() -> MutableMapping[str, Any]:
        if queue:
            return {
                "type": "http.request",
                "body": queue.pop(0),
                "more_body": bool(queue) or then_stall or disconnect,
            }
        if disconnect:
            return {"type": "http.disconnect"}
        if then_stall:
            await asyncio.sleep(60)
        return {"type": "http.request", "body": b"", "more_body": False}

    return receive


def upload(
    client: httpx.AsyncClient,
    owner: dict[str, str],
    workspace: str,
    data: bytes = CLIP,
    content_type: str = "audio/webm",
) -> Awaitable[httpx.Response]:
    return client.post(
        f"{PATH}?workspace_id={workspace}",
        headers=owner,
        files={"audio": ("clip.webm", data, content_type)},
    )


class Calls:
    def __init__(self, engine: AsyncEngine | None = None, delay: float = 0) -> None:
        self.count = 0
        self.held_during_call: list[int] = []
        self.delay = delay
        self.now = 0
        self.engine = engine
        if engine is not None:
            event.listen(engine.sync_engine.pool, "checkout", self._out)
            event.listen(engine.sync_engine.pool, "checkin", self._in)

    def _out(self, *_: object) -> None:
        self.now += 1

    def _in(self, *_: object) -> None:
        self.now -= 1

    def close(self) -> None:
        if self.engine is not None:
            event.remove(self.engine.sync_engine.pool, "checkout", self._out)
            event.remove(self.engine.sync_engine.pool, "checkin", self._in)


def answering(monkeypatch: pytest.MonkeyPatch, calls: Calls) -> None:
    async def call(self: OpenAiTranscriber, spec: object, audio: object) -> Any:
        calls.count += 1
        calls.held_during_call.append(calls.now)
        await asyncio.sleep(calls.delay)
        return SimpleNamespace(text=SENTENCE, usage=None)

    monkeypatch.setattr(OpenAiTranscriber, "_call", call)


async def priced_dictation(
    client: httpx.AsyncClient,
    owner: dict[str, str],
    workspace: str,
    monkeypatch: pytest.MonkeyPatch,
    price: str,
) -> None:
    monkeypatch.setattr(OpenAiTranscriptionProbe, "_transcribe", transcribing("", []))
    provider = await dictation_provider(client, owner, workspace)
    saved = await assign(
        client,
        owner,
        workspace,
        provider,
        "transcribe",
        "gpt-4o-mini-transcribe",
        usd_per_minute=price,
    )
    assert saved.status_code == 200, saved.text


async def test_the_offline_route_answers_the_measured_length_and_writes_no_usage_row(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)

    heard = await upload(client, owner, workspace)

    rows = await sql(
        migrated_url, f"SELECT count(*) FROM ai_usage WHERE workspace_id = '{workspace}'"
    )
    assert heard.status_code == 200, heard.text
    assert heard.json()["seconds"] == 4
    assert "4 seconds" in heard.json()["text"]
    assert rows == [(0,)]


async def test_every_refusal_that_needs_no_audio_comes_before_one_byte_of_the_body(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    redis_endpoint: tuple[str, int],
) -> None:
    owner, workspace = await team(client, mailbox)
    stranger = {"Authorization": "Bearer nonsense"}
    app = client._transport.app  # type: ignore[attr-defined]
    await client.put(f"{WORKSPACES}/{workspace}/assistant", headers=owner, json={"enabled": False})

    switched_off = await asgi(app, refusing_to_read(), headers=owner, workspace=workspace)
    unauthenticated = await asgi(app, refusing_to_read(), headers=stranger, workspace=workspace)
    unscoped = await asgi(app, refusing_to_read(), headers=owner, workspace=None)
    oversize = await asgi(
        app,
        refusing_to_read(),
        headers={"Content-Length": str(MAX_AUDIO_BYTES + 64 * 1024 + 1)},
        workspace=workspace,
    )
    async with variant(
        migrated_url,
        redis_endpoint,
        assistant=AssistantSettings(_env_file=None, ASSISTANT_DICTATION=False),
    ) as killed:
        killed_reply = await asgi(killed, refusing_to_read(), headers=owner, workspace=workspace)
    async with variant(
        migrated_url,
        redis_endpoint,
        ai=AiSettings(
            _env_file=None, PROVIDER_KEY=SEALING_KEY, PLATFORM_TRANSCRIBE_PROVIDER="disabled"
        ),
    ) as unrouted:
        await client.put(
            f"{WORKSPACES}/{workspace}/assistant", headers=owner, json={"enabled": True}
        )
        no_route = await asgi(unrouted, refusing_to_read(), headers=owner, workspace=workspace)

    assert [
        r.error for r in (switched_off, unauthenticated, unscoped, oversize, killed_reply, no_route)
    ] == [
        "assistant_disabled",
        "invalid_credentials",
        "validation_error",
        "payload_too_large",
        "transcription_unavailable",
        "transcription_unavailable",
    ]
    assert oversize.status == 413


async def test_a_five_mebibyte_upload_succeeds_with_every_temporary_file_forbidden(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, workspace = await team(client, mailbox)

    def forbidden(*_: object, **__: object) -> None:
        raise AssertionError("touched the disk")

    for name in ("SpooledTemporaryFile", "TemporaryFile", "NamedTemporaryFile", "mkstemp"):
        monkeypatch.setattr(tempfile, name, forbidden)
    monkeypatch.setattr("starlette.formparsers.SpooledTemporaryFile", forbidden)

    heard = await upload(client, owner, workspace, padded_to(5 * 1024 * 1024))

    assert heard.status_code == 200, heard.text


async def test_the_audio_path_takes_ten_mebibytes_and_everything_else_keeps_its_one(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, workspace = await team(client, mailbox)
    app = client._transport.app  # type: ignore[attr-defined]

    exact = await upload(client, owner, workspace, padded_to(MAX_AUDIO_BYTES))
    over = await upload(client, owner, workspace, padded_to(MAX_AUDIO_BYTES + 1))
    elsewhere = await client.post("/api/v1/auth/login", content=b"x" * (1024 * 1024 + 1))
    body, content_type = multipart(padded_to(MAX_AUDIO_BYTES + 1))
    streamed = await asgi(
        app,
        chunks([body[i : i + 1_000_000] for i in range(0, len(body), 1_000_000)]),
        headers={"Authorization": owner["Authorization"], "Content-Type": content_type},
        workspace=workspace,
    )

    assert exact.status_code == 200, exact.text
    assert (over.status_code, over.json()["error"]["code"]) == (413, "payload_too_large")
    assert elsewhere.status_code == 413
    assert (streamed.status, streamed.error) == (413, "payload_too_large")


async def test_no_pooled_connection_is_held_while_the_body_arrives_or_the_provider_answers(
    app: FastAPI,
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, workspace = await team(client, mailbox)
    await priced_dictation(client, owner, workspace, monkeypatch, "0.006")
    engine = await app.state.dishka_container.get(AsyncEngine)
    calls = Calls(engine)
    answering(monkeypatch, calls)
    body, content_type = multipart(CLIP)
    held_while_receiving: list[int] = []
    pieces = [body[:100], body[100:5000], body[5000:]]

    inner = chunks(pieces)

    async def watching() -> MutableMapping[str, Any]:
        held_while_receiving.append(calls.now)
        return await inner()

    try:
        reply = await asgi(
            app,
            watching,
            headers={"Authorization": owner["Authorization"], "Content-Type": content_type},
            workspace=workspace,
        )
    finally:
        calls.close()

    assert reply.status == 200, reply.body
    assert held_while_receiving
    assert set(held_while_receiving) == {0}
    assert calls.held_during_call == [0]


async def test_a_measured_length_is_billed_through_the_workspace_budget_and_one_clip_fits_one_room(
    app: FastAPI,
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, workspace = await team(client, mailbox)
    await priced_dictation(client, owner, workspace, monkeypatch, "0.15")
    budget = await client.put(
        f"{WORKSPACES}/{workspace}/ai/budget", headers=owner, json={"daily_usd": "0.02"}
    )
    colleague = await verified(client, mailbox, "editor@example.com", "editor")
    await invite_and_accept(
        client, mailbox, workspace, owner, colleague, email="editor@example.com", role="editor"
    )
    calls = Calls(delay=0.4)
    answering(monkeypatch, calls)

    answers = await asyncio.gather(
        upload(client, owner, workspace), upload(client, colleague, workspace)
    )

    rows = await sql(
        migrated_url,
        "SELECT purpose, audio_ms, cost_usd, outcome, cost_estimated FROM ai_usage "
        f"WHERE workspace_id = '{workspace}' AND purpose = 'transcribe'",
    )
    held = await sql(
        migrated_url, f"SELECT count(*) FROM ai_reservations WHERE workspace_id = '{workspace}'"
    )
    assert budget.status_code == 200, budget.text
    assert sorted(answer.status_code for answer in answers) == [200, 402]
    assert {answer.json()["error"]["code"] for answer in answers if answer.status_code == 402} == {
        "ai_budget_exceeded"
    }
    assert calls.count == 1
    assert [(r[0], r[1], float(str(r[2])), r[3], r[4]) for r in rows] == [
        ("transcribe", 3220, 0.01, "ok", False)
    ]
    assert held == [(0,)]


async def test_a_budget_without_a_price_refuses_before_anything_is_sent(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, workspace = await team(client, mailbox)
    await priced_dictation(client, owner, workspace, monkeypatch, "0.006")
    await sql(
        migrated_url,
        f"UPDATE ai_assignments SET usd_per_minute = NULL WHERE workspace_id = '{workspace}'",
    )
    await sql(
        migrated_url,
        "INSERT INTO ai_budgets (workspace_id, daily_usd, updated_at) "
        f"VALUES ('{workspace}', 5, now())",
    )
    calls = Calls()
    answering(monkeypatch, calls)

    refused = await upload(client, owner, workspace)

    assert (refused.status_code, refused.json()["error"]["code"]) == (402, "ai_cost_unknown")
    assert calls.count == 0


async def test_the_assistant_state_says_whether_dictation_can_work_and_survives_a_dead_redis(
    app: FastAPI,
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    redis_endpoint: tuple[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, workspace = await team(client, mailbox)
    state = f"{WORKSPACES}/{workspace}/assistant"
    platform = (await client.get(state, headers=owner)).json()
    await priced_dictation(client, owner, workspace, monkeypatch, "0.006")
    workspace_route = (await client.get(state, headers=owner)).json()
    async with (
        variant(
            migrated_url,
            redis_endpoint,
            assistant=AssistantSettings(_env_file=None, ASSISTANT_DICTATION=False),
        ) as killed,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=killed), base_url="https://testserver"
        ) as other,
    ):
        off = (await other.get(state, headers=owner)).json()
    async with (
        variant(migrated_url, (redis_endpoint[0], 1)) as no_redis,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=no_redis), base_url="https://testserver"
        ) as other,
    ):
        down = (await other.get(state, headers=owner)).json()

    limits = {"max_seconds": 120, "max_bytes": 10_485_760}
    assert platform["dictation"] == {"usable": True, "source": "platform", **limits}
    assert workspace_route["dictation"] == {"usable": True, "source": "workspace", **limits}
    assert workspace_route["allowance"] is None
    assert off["dictation"]["usable"] is False
    assert down["dictation"] == {"usable": True, "source": "workspace", **limits}


async def test_a_slow_upload_times_out_and_a_dropped_one_leaves_nothing_and_both_free_the_slot(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    redis_endpoint: tuple[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, workspace = await team(client, mailbox)
    await priced_dictation(client, owner, workspace, monkeypatch, "0.006")
    calls = Calls()
    answering(monkeypatch, calls)
    body, content_type = multipart(CLIP)
    headers = {"Authorization": owner["Authorization"], "Content-Type": content_type}
    fast = AssistantSettings(_env_file=None, DICTATION_UPLOAD_SECONDS=5).model_copy(
        update={"dictation_upload_seconds": 0.4}
    )
    async with variant(migrated_url, redis_endpoint, assistant=fast) as served:
        slots = await served.state.dishka_container.get(DictationSlots)
        started = slots.free
        slow = await asgi(
            served, chunks([body[:200]], then_stall=True), headers=headers, workspace=workspace
        )
        free_after_slow = slots.free
        await asgi(
            served, chunks([body[:200]], disconnect=True), headers=headers, workspace=workspace
        )
        free_after_drop = slots.free
        async with slots.take(), slots.take():
            busy = await asgi(served, chunks([body]), headers=headers, workspace=workspace)
    leftovers = await sql(
        migrated_url,
        f"SELECT (SELECT count(*) FROM ai_usage WHERE workspace_id = '{workspace}' "
        "AND purpose = 'transcribe'), "
        f"(SELECT count(*) FROM ai_reservations WHERE workspace_id = '{workspace}')",
    )

    assert (slow.status, slow.error) == (408, "audio_upload_timeout")
    assert (free_after_slow, free_after_drop) == (started, started)
    assert (busy.status, busy.error, busy.headers["retry-after"]) == (503, "dictation_busy", "5")
    assert leftovers == [(0, 0)]
    assert calls.count == 0
