from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine

from src.app.bootstrap import create_app
from src.app.core.config.settings import AiSettings, GenerationSettings
from tests.conftest import settings_for
from tests.e2e.test_ai_providers import SEALING_KEY
from tests.e2e.test_fleet import team
from tests.e2e.test_pull import PLAYBOOKS
from tests.e2e.test_workspaces import WORKSPACES

if TYPE_CHECKING:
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
            update={
                "ai": AiSettings(_env_file=None, PROVIDER_KEY=SEALING_KEY),
                "generation": GenerationSettings(_env_file=None, GENERATION_PROVIDER="fake"),
            }
        )
    )


class Peak:
    def __init__(self, engine: AsyncEngine) -> None:
        self.now = 0
        self.highest = 0
        event.listen(engine.sync_engine.pool, "checkout", self._out)
        event.listen(engine.sync_engine.pool, "checkin", self._in)

    def _out(self, *_: Any) -> None:
        self.now += 1
        self.highest = max(self.highest, self.now)

    def _in(self, *_: Any) -> None:
        self.now -= 1

    def reset(self) -> None:
        self.highest = self.now


async def test_resolving_a_model_never_asks_the_pool_for_a_second_connection(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, workspace = await team(client, mailbox)
    peak = Peak(await app.state.dishka_container.get(AsyncEngine))
    calls = [
        client.build_request("GET", f"/api/v1/generation?workspace={workspace}", headers=owner),
        client.build_request("GET", f"{WORKSPACES}/{workspace}/ai/routes", headers=owner),
        client.build_request(
            "POST",
            f"{PLAYBOOKS}/generate",
            headers=owner,
            json={
                "workspace_id": workspace,
                "description": "install nginx",
                "targets": ["ubuntu"],
            },
        ),
    ]

    peaks = []
    for call in calls:
        peak.reset()
        answer = await client.send(call)
        assert answer.status_code == 200, answer.text
        peaks.append(peak.highest)

    assert peaks == [1, 1, 1]
