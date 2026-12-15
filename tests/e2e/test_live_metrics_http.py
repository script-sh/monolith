"""Live metrics end to end: a page asks, the heartbeat and the job poll tell the agent, its samples
come back through the stream, and the caps hold (`MACHINE_INSIGHT_PLAN` 11.1)."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from redis.asyncio import Redis

from src.app.application.common.ports.live_samples import LiveLimitError
from src.app.bootstrap import create_app
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.infrastructure.cache.redis_live_samples import RedisLiveSamples
from tests.conftest import settings_for
from tests.e2e.test_access_tokens import bearer
from tests.e2e.test_assistant_chat_connections import OpenStream
from tests.e2e.test_fleet import team
from tests.e2e.test_machine_jobs import poll, ready_machine
from tests.e2e.test_machines import machine_token
from tests.e2e.test_versionless_jobs import calm
from tests.e2e.test_workspaces import invite_and_accept, verified

if TYPE_CHECKING:
    import httpx
    from fastapi import FastAPI

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration


@pytest.fixture
def app(app: FastAPI, migrated_url: str, redis_endpoint: tuple[str, int]) -> FastAPI:
    host, port = redis_endpoint
    return create_app(settings_for(migrated_url, redis_host=host, redis_port=port))


SAMPLE = {"samples": 1, "cpu_percent_avg": 12.5, "cpu_per_core": [10.0, 15.0]}


async def watching(client: httpx.AsyncClient, who: dict[str, str], machine: dict[str, Any]) -> Any:
    return await client.post(f"/api/v1/machines/{machine['machine_id']}/live", headers=who)


async def test_a_watched_machine_is_told_by_every_channel_and_its_samples_reach_the_stream(
    app: FastAPI,
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    redis_endpoint: tuple[str, int],
) -> None:
    calm(redis_endpoint)
    owner, workspace = await team(client, mailbox)
    stranger = await verified(client, mailbox, "stranger@example.com", "stranger")
    token = await machine_token(client, owner, workspace)
    watched = await ready_machine(client, token["token"], "web-1")
    idle = await ready_machine(client, token["token"], "db-1")
    credential = bearer(watched["credential"])
    calm(redis_endpoint)

    before = await client.post("/api/v1/agent/live", headers=credential, json={"metrics": SAMPLE})
    refused = await watching(client, stranger, watched)
    asked = await watching(client, owner, watched)
    polled = await poll(client, watched["credential"])
    idle_poll = await poll(client, idle["credential"])
    beat_answer = await client.post(
        "/api/v1/agent/heartbeat",
        headers=credential,
        json={"protocol": 2, "heartbeat_seconds": 30, "boot_id": "b1", "capabilities": []},
    )
    posted = await client.post("/api/v1/agent/live", headers=credential, json={"metrics": SAMPLE})
    await asyncio.sleep(1.1)
    unknown_field = await client.post(
        "/api/v1/agent/live", headers=credential, json={"metrics": {**SAMPLE, "shell": "id"}}
    )
    idle_post = await client.post(
        "/api/v1/agent/live", headers=bearer(idle["credential"]), json={"metrics": SAMPLE}
    )
    stream = OpenStream(app, f"/api/v1/machines/{watched['machine_id']}/live/stream", owner)
    try:
        frame = ""
        while "event: sample" not in frame:
            frame += await stream.next_body()
    finally:
        await stream.close()

    assert before.json() == {"live_until": None, "interval_seconds": None}
    assert refused.status_code == 403
    assert asked.status_code == 200 and asked.json()["interval_seconds"] == 2
    assert polled.status_code == 204 and "x-scriptsh-live-until" in polled.headers
    assert "x-scriptsh-live-until" not in idle_poll.headers
    assert beat_answer.json()["live_interval_seconds"] == 2
    assert beat_answer.json()["live_until"] is not None
    assert unknown_field.status_code == 422
    assert unknown_field.json()["error"]["code"] == "invalid_live_sample"
    assert posted.json()["live_until"] is not None
    assert idle_post.json() == {"live_until": None, "interval_seconds": None}
    data = json.loads(frame.split("data: ", 1)[1].split("\n", 1)[0])
    assert data["metrics"]["cpu_per_core"] == [10.0, 15.0] and "at" in data


async def test_a_viewer_may_watch_and_a_revoked_machine_cannot_be(
    client: httpx.AsyncClient, mailbox: Mailbox, redis_endpoint: tuple[str, int]
) -> None:
    calm(redis_endpoint)
    owner, workspace = await team(client, mailbox)
    viewer = await verified(client, mailbox, "viewer@example.com", "viewer")
    await invite_and_accept(
        client, mailbox, workspace, owner, viewer, email="viewer@example.com", role="viewer"
    )
    token = await machine_token(client, owner, workspace)
    machine = await ready_machine(client, token["token"], "web-1")

    by_viewer = await watching(client, viewer, machine)
    revoked = await client.delete(f"/api/v1/machines/{machine['machine_id']}", headers=owner)
    after = await watching(client, owner, machine)

    assert by_viewer.status_code == 200
    assert revoked.status_code == 204
    assert after.status_code == 404


async def test_caps_count_machines_not_requests_and_free_a_slot_when_the_window_lapses(
    redis_endpoint: tuple[str, int],
) -> None:
    calm(redis_endpoint)
    client = Redis(host=redis_endpoint[0], port=redis_endpoint[1], decode_responses=True)
    live = RedisLiveSamples(client)
    workspace, other = WorkspaceId(uuid.uuid4()), WorkspaceId(uuid.uuid4())
    first, second, third = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    now = datetime.now(UTC)
    caps = {"window_seconds": 300, "workspace_limit": 1, "deployment_limit": 2}
    try:
        await live.request(workspace, first, now, **caps)
        again = await live.request(workspace, first, now, **caps)
        with pytest.raises(LiveLimitError) as in_workspace:
            await live.request(workspace, second, now, **caps)
        await live.request(other, second, now, **caps)
        with pytest.raises(LiveLimitError) as on_deployment:
            await live.request(WorkspaceId(uuid.uuid4()), third, now, **caps)
        later = now + timedelta(seconds=301)
        freed = await live.request(workspace, second, later, **caps)
        gone = await live.until(first, later)
        await live.publish(first, "one", keep=150)
        await live.publish(first, "two", keep=150)
        entries = await live.read(first, "0-0", 100)
        resumed = await live.read(first, entries[0].id, 100)
    finally:
        await client.aclose()

    assert again > now
    assert in_workspace.value.scope == "workspace"
    assert on_deployment.value.scope == "deployment"
    assert freed > later and gone is None
    assert [entry.sample for entry in entries] == ["one", "two"]
    assert [entry.sample for entry in resumed] == ["two"]
