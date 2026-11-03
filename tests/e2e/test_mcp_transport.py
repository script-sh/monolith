from __future__ import annotations

import asyncio
import socket
import threading
import time
from typing import TYPE_CHECKING, Any

import httpx
import httpx2
import pytest
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from src.app.core import telemetry
from src.app.core.config.settings import McpSettings
from src.app.mcp.app import create
from tests.conftest import settings_for
from tests.e2e.test_fleet import enrol, team
from tests.e2e.test_machines import machine_token
from tests.e2e.test_workspaces import WORKSPACES

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi import FastAPI
    from starlette.types import ASGIApp

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

MODES = ["legacy", "auto"]
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}
DISCOVER = {"jsonrpc": "2.0", "id": 1, "method": "server/discover", "params": {}}
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class Running:
    def __init__(self, app: ASGIApp) -> None:
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}/mcp"
        self._server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning")
        )
        self._thread = threading.Thread(target=self._server.run, daemon=True)

    def __enter__(self) -> Running:
        self._thread.start()
        deadline = time.monotonic() + 15
        while not self._server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("the MCP server did not start")
            time.sleep(0.05)
        return self

    def __exit__(self, *_: object) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=10)


def mcp_settings(migrated_url: str, redis_endpoint: tuple[str, int], **mcp: Any) -> Any:
    host, port = redis_endpoint
    settings = settings_for(migrated_url, redis_host=host, redis_port=port)
    settings.mcp = McpSettings(_env_file=None, **mcp)
    return settings


@pytest.fixture
def mcp_server(
    app: FastAPI, migrated_url: str, redis_endpoint: tuple[str, int]
) -> Iterator[Running]:
    with Running(create(mcp_settings(migrated_url, redis_endpoint))) as running:
        yield running


def connect(running: Running, key: str, mode: str) -> Client:
    http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {key}"}, timeout=30)
    return Client(streamable_http_client(running.url, http_client=http), mode=mode)


async def operator(
    client: httpx.AsyncClient, owner: dict[str, str], workspace: str, **body: Any
) -> dict[str, Any]:
    made = await client.post(
        f"{WORKSPACES}/{workspace}/operators",
        headers=owner,
        json={"name": f"agent-{time.monotonic_ns()}", **body},
    )
    assert made.status_code == 201, made.text
    created: dict[str, Any] = made.json()
    return created


async def raw(running: Running, body: dict[str, Any], **headers: str) -> httpx.Response:
    async with httpx.AsyncClient(timeout=10) as http:
        return await http.post(running.url, json=body, headers={**HEADERS, **headers})


async def test_every_wrong_key_gets_one_bare_401_on_the_first_request_of_either_era(
    client: httpx.AsyncClient, mailbox: Mailbox, mcp_server: Running
) -> None:
    owner, workspace = await team(client, mailbox)
    revoked = await operator(client, owner, workspace)
    await client.delete(f"/api/v1/operators/{revoked['operator']['id']}", headers=owner)
    live = await operator(client, owner, workspace)

    answers = [
        await raw(mcp_server, body, **({} if key is None else {"Authorization": f"Bearer {key}"}))
        for body in (INITIALIZE, DISCOVER)
        for key in (None, "ssok_not_a_real_key_at_all_xxxxxxxxxxxxxxxx", revoked["secret"])
    ]
    accepted = await raw(mcp_server, INITIALIZE, Authorization=f"Bearer {live['secret']}")

    for answer in answers:
        assert answer.status_code == 401
        assert answer.headers["www-authenticate"] == "Bearer"
        assert answer.content == b""
    assert accepted.status_code == 200, accepted.text


async def test_a_deleted_workspace_closes_its_keys(
    client: httpx.AsyncClient, mailbox: Mailbox, mcp_server: Running
) -> None:
    owner, workspace = await team(client, mailbox)
    made = await operator(client, owner, workspace)

    await client.delete(f"{WORKSPACES}/{workspace}", headers=owner)
    answer = await raw(mcp_server, DISCOVER, Authorization=f"Bearer {made['secret']}")

    assert answer.status_code == 401


@pytest.mark.parametrize("mode", MODES)
async def test_an_agent_sees_its_tools_reads_its_scope_and_reads_refusals_as_results(
    client: httpx.AsyncClient, mailbox: Mailbox, mcp_server: Running, mode: str
) -> None:
    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)
    await enrol(client, token["token"], "web-prod", "env=prod")
    dev = await enrol(client, token["token"], "web-dev", "env=dev")
    narrow = await operator(client, owner, workspace, capabilities=["get_machine"])
    broad = await operator(client, owner, workspace, selector="env=prod")
    paused = await operator(client, owner, workspace)
    await client.post(f"/api/v1/operators/{paused['operator']['id']}/pause", headers=owner)

    async with connect(mcp_server, narrow["secret"], mode) as agent:
        narrow_tools = (await agent.list_tools()).tools
    async with connect(mcp_server, paused["secret"], mode) as agent:
        paused_tools = (await agent.list_tools()).tools
    async with connect(mcp_server, broad["secret"], mode) as agent:
        listed = await agent.call_tool("list_machines", {})
        outside = await agent.call_tool("get_machine", {"machine_id": dev["machine_id"]})
    async with connect(mcp_server, narrow["secret"], mode) as agent:
        hidden = await agent.call_tool("list_machines", {})

    assert [tool.name for tool in narrow_tools] == ["get_machine"]
    assert narrow_tools[0].annotations is not None
    assert narrow_tools[0].annotations.read_only_hint is True
    assert "machine_id" in narrow_tools[0].input_schema["properties"]
    assert paused_tools == []
    assert listed.is_error is False
    assert [m["name"] for m in listed.structured_content["machines"]] == ["web-prod"]
    assert outside.is_error is True
    assert outside.structured_content["error"]["code"] == "out_of_scope"
    assert outside.structured_content["error"]["bound"] == "selector env=prod"
    assert hidden.is_error is True
    assert hidden.structured_content["error"]["code"] == "not_allowed"


@pytest.mark.parametrize("mode", MODES)
async def test_two_keys_at_once_each_see_their_own_machines(
    client: httpx.AsyncClient, mailbox: Mailbox, mcp_server: Running, mode: str
) -> None:
    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)
    await enrol(client, token["token"], "web-prod", "env=prod")
    await enrol(client, token["token"], "web-dev", "env=dev")
    prod = await operator(client, owner, workspace, selector="env=prod")
    dev = await operator(client, owner, workspace, selector="env=dev")

    async def names(key: str) -> list[str]:
        seen: list[str] = []
        async with connect(mcp_server, key, mode) as agent:
            for _ in range(5):
                result = await agent.call_tool("list_machines", {})
                seen.extend(m["name"] for m in result.structured_content["machines"])
        return seen

    prod_seen, dev_seen = await asyncio.gather(names(prod["secret"]), names(dev["secret"]))

    assert set(prod_seen) == {"web-prod"}
    assert set(dev_seen) == {"web-dev"}


async def test_the_per_key_limit_answers_429_and_a_limiter_outage_lets_requests_pass(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    redis_endpoint: tuple[str, int],
) -> None:
    owner, workspace = await team(client, mailbox)
    made = await operator(client, owner, workspace)
    auth = {"Authorization": f"Bearer {made['secret']}"}
    limited = create(mcp_settings(migrated_url, redis_endpoint, MCP_REQUESTS_PER_MINUTE=2))
    with Running(limited) as running:
        answers = [await raw(running, DISCOVER, **auth) for _ in range(3)]
    unreachable = mcp_settings(migrated_url, redis_endpoint, MCP_REQUESTS_PER_MINUTE=1)
    unreachable.redis.port = free_port()
    with Running(create(unreachable)) as running:
        down = [await raw(running, DISCOVER, **auth) for _ in range(3)]

    assert [answer.status_code for answer in answers] == [200, 200, 429]
    assert int(answers[2].headers["retry-after"]) >= 1
    assert [answer.status_code for answer in down] == [200, 200, 200]


async def test_a_host_outside_the_allow_list_is_refused(
    client: httpx.AsyncClient, mailbox: Mailbox, mcp_server: Running
) -> None:
    owner, workspace = await team(client, mailbox)
    made = await operator(client, owner, workspace)

    answer = await raw(
        mcp_server, DISCOVER, Authorization=f"Bearer {made['secret']}", Host="evil.example"
    )

    assert answer.status_code == 421


async def test_no_span_carries_the_key_or_the_arguments(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    redis_endpoint: tuple[str, int],
) -> None:
    owner, workspace = await team(client, mailbox)
    made = await operator(client, owner, workspace)
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    traced = telemetry.instrument_asgi(create(mcp_settings(migrated_url, redis_endpoint)), provider)
    with Running(traced) as running:
        async with connect(running, made["secret"], "legacy") as agent:
            await agent.call_tool("list_machines", {"selector": "secret-label=hunter2"})

    spans = exporter.get_finished_spans()
    recorded = " ".join(
        f"{key}={value!r}" for span in spans for key, value in (span.attributes or {}).items()
    )
    assert spans
    assert made["secret"] not in recorded
    assert "hunter2" not in recorded
