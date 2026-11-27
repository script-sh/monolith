from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from src.app.bootstrap import create_app
from src.app.core.config.settings import AssistantSettings
from tests.conftest import settings_for
from tests.e2e.test_ai_connections import Peak
from tests.e2e.test_assistant_chats import SESSIONS, listing, start
from tests.e2e.test_assistant_gate import crew_of

if TYPE_CHECKING:
    from collections.abc import MutableMapping

    import httpx
    from fastapi import FastAPI

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration


@pytest.fixture
def app(app: FastAPI, migrated_url: str, redis_endpoint: tuple[str, int]) -> FastAPI:
    host, port = redis_endpoint
    settings = settings_for(migrated_url, redis_host=host, redis_port=port)
    return create_app(
        settings.model_copy(
            update={"assistant": AssistantSettings(_env_file=None, ASSISTANT_STREAM_SECONDS=30)}
        )
    )


class OpenStream:
    def __init__(self, app: FastAPI, path: str, headers: dict[str, str]) -> None:
        self.messages: asyncio.Queue[MutableMapping[str, Any]] = asyncio.Queue()
        self._closed = asyncio.Event()
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "https",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": [(name.lower().encode(), value.encode()) for name, value in headers.items()]
            + [(b"host", b"testserver")],
            "server": ("testserver", 443),
            "client": ("127.0.0.1", 1),
        }

        async def receive() -> dict[str, Any]:
            await self._closed.wait()
            return {"type": "http.disconnect"}

        async def send(message: MutableMapping[str, Any]) -> None:
            await self.messages.put(message)

        self._task = asyncio.create_task(app(scope, receive, send))

    async def next_body(self) -> str:
        while True:
            message = await asyncio.wait_for(self.messages.get(), timeout=5)
            if message["type"] == "http.response.body" and message.get("body"):
                return bytes(message["body"]).decode()

    async def close(self) -> None:
        self._closed.set()
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task


async def test_posting_peaks_at_one_connection_and_a_waiting_stream_holds_none(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url)
    owner = crew.owner.headers
    peak = Peak(await app.state.dishka_container.get(AsyncEngine))

    peak.reset()
    chat = await start(client, owner, crew.workspace)
    opened = peak.highest
    peak.reset()
    await client.post(f"{SESSIONS}/{chat}/messages", headers=owner, json={"text": "again"})
    posted = peak.highest
    peak.reset()
    await client.get(listing(crew.workspace), headers=owner)
    listed = peak.highest

    peak.reset()
    stream = OpenStream(app, f"{SESSIONS}/{chat}/stream", owner)
    try:
        replay = await stream.next_body()
        await asyncio.sleep(0.5)
        idle_now, idle_highest = peak.now, peak.highest
        peak.reset()
        await client.post(f"{SESSIONS}/{chat}/messages", headers=owner, json={"text": "live"})
        woken = await stream.next_body()
        while "event: part" not in woken or '"live"' not in woken:
            woken = await stream.next_body()
    finally:
        await stream.close()

    assert (opened, posted, listed) == (1, 1, 1)
    assert "id: 1" in replay
    assert (idle_now, idle_highest) == (0, 1)
    assert '"live"' in woken


async def status_of(stream: OpenStream) -> int:
    while True:
        message = await asyncio.wait_for(stream.messages.get(), timeout=5)
        if message["type"] == "http.response.start":
            return int(message["status"])


async def test_a_person_holds_a_bounded_number_of_streams_and_a_closed_one_frees_its_slot(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    """AV-7: every open stream re-reads the table every few seconds, so one token opening a
    thousand of them was a database flood. The seventh is refused; closing one lets one more in."""
    crew = await crew_of(client, mailbox, migrated_url)
    owner = crew.owner.headers
    chat = await start(client, owner, crew.workspace)
    path = f"{SESSIONS}/{chat}/stream"

    streams = [OpenStream(app, path, owner) for _ in range(6)]
    try:
        opened = [await status_of(stream) for stream in streams]
        refused = await client.get(path, headers=owner)
        await streams.pop().close()
        streams.append(OpenStream(app, path, owner))
        reopened = await status_of(streams[-1])
    finally:
        for stream in streams:
            await stream.close()

    assert opened == [200] * 6
    assert (refused.status_code, refused.json()["error"]["code"]) == (429, "too_many_streams")
    assert refused.headers["retry-after"] == "10"
    assert reopened == 200
