"""With `SIGNING_KEY` unset no job can be signed, so every dispatch path refuses up front instead
of writing rows no agent would ever claim (`COMMAND_CHANNEL_SPEC.md`, `503 signing_off`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx
import pytest

from src.app.bootstrap import create_app
from src.app.core.config.settings import SigningSettings
from tests.conftest import settings_for
from tests.e2e.test_access_tokens import sql
from tests.e2e.test_fleet import team
from tests.e2e.test_machine_jobs import dispatch, ready_machine
from tests.e2e.test_machines import machine_token
from tests.e2e.test_operators import create, invoke
from tests.e2e.test_workspaces import team_playbook

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from fastapi import FastAPI

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration


@pytest.fixture
def unsigned_app(app: FastAPI, migrated_url: str, redis_endpoint: tuple[str, int]) -> FastAPI:
    host, port = redis_endpoint
    settings = settings_for(migrated_url, redis_host=host, redis_port=port)
    return create_app(
        settings.model_copy(update={"signing": SigningSettings(_env_file=None, SIGNING_KEY=None)})
    )


@pytest.fixture
async def unsigned(unsigned_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with (
        unsigned_app.router.lifespan_context(unsigned_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=unsigned_app), base_url="https://testserver"
        ) as opened,
    ):
        yield opened


async def test_with_signing_off_a_person_and_an_operator_are_refused_and_nothing_is_queued(
    unsigned_app: FastAPI, unsigned: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(unsigned, mailbox)
    _, version = await team_playbook(unsigned, owner, workspace, private=True)
    token = await machine_token(unsigned, owner, workspace)
    machine = await ready_machine(unsigned, token["token"], "web-1")
    operator = await create(unsigned, owner, workspace, risk_ceiling="propose")

    person = await dispatch(unsigned, owner, version, machine_ids=[machine["machine_id"]])
    check = await invoke(
        unsigned_app,
        operator["secret"],
        "request_drift_check",
        {"version_id": version, "machine_ids": [machine["machine_id"]]},
    )

    assert person.status_code == 503, person.text
    assert person.json()["error"]["code"] == "signing_off"
    assert check.error is not None
    assert (check.error["code"], check.error.get("reason")) == ("conflict", "signing_off")
    assert await sql(migrated_url, "SELECT count(*) FROM jobs") == [(0,)]
