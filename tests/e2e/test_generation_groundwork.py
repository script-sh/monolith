"""The catalog, the dry run and required variables, over HTTP (`GROUNDWORK_SPEC.md`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from src.app.application.playbooks.services.validate_throttle import ValidateThrottle
from src.app.core.errors.base import TooManyRequestsError
from src.app.domain.steps.value_objects.module_name import ModuleName
from tests.e2e.test_pull import PLAYBOOKS, package, sign_in

if TYPE_CHECKING:
    import httpx

    from src.app.domain.users.value_objects.user_id import UserId

pytestmark = pytest.mark.integration

VALIDATE = f"{PLAYBOOKS}/validate"
NEEDS_A_TOKEN = {"payload": {"module": "raw_shell", "script": 'curl -H "x: $API_TOKEN" x\n'}}


async def stored_steps(migrated_url: str) -> int:
    engine = create_async_engine(migrated_url)
    try:
        async with engine.connect() as connection:
            return int((await connection.execute(text("SELECT count(*) FROM steps"))).scalar_one())
    finally:
        await engine.dispose()


async def test_the_catalog_describes_every_module_without_credentials(
    client: httpx.AsyncClient,
) -> None:
    listed = await client.get("/api/v1/modules", headers={"Authorization": ""})

    assert listed.status_code == 200
    assert listed.headers["cache-control"] == "public, max-age=3600"
    items = listed.json()["items"]
    assert sorted(item["name"] for item in items) == sorted(ModuleName)
    assert all("properties" in item["json_schema"] for item in items)


async def test_a_dry_run_answers_with_the_script_and_stores_nothing(
    client: httpx.AsyncClient, migrated_url: str
) -> None:
    headers = await sign_in(client)
    before = await stored_steps(migrated_url)

    checked = await client.post(
        VALIDATE,
        headers=headers,
        json={
            "os_target": "ubuntu",
            "context": {"env": {"DB_URL": "postgres://app:${DB_PASSWORD}@db/app"}},
            "steps": [package("nginx"), NEEDS_A_TOKEN],
        },
    )

    assert checked.status_code == 200, checked.text
    body = checked.json()
    assert body["ok"] is True
    assert "apt-get install -y -- nginx" in body["script"]
    assert body["required_variables"] == ["API_TOKEN", "DB_PASSWORD"]
    assert await stored_steps(migrated_url) == before
    assert (await client.get(PLAYBOOKS, headers=headers)).json()["total"] == 0


async def test_a_refusal_is_an_answer_with_the_findings_a_publish_would_give(
    client: httpx.AsyncClient,
) -> None:
    headers = await sign_in(client)

    checked = await client.post(
        VALIDATE,
        headers=headers,
        json={"os_target": "ubuntu", "steps": [{"payload": {"module": "command", "argv": ["rm"]}}]},
    )

    assert checked.status_code == 200
    assert checked.json()["ok"] is False
    assert [finding["code"] for finding in checked.json()["findings"]] == ["command_not_allowed"]
    assert checked.json()["script"] is None


async def test_a_malformed_step_is_still_a_422(client: httpx.AsyncClient) -> None:
    headers = await sign_in(client)

    checked = await client.post(
        VALIDATE,
        headers=headers,
        json={"os_target": "ubuntu", "steps": [{"payload": {"module": "nope"}}]},
    )

    assert checked.status_code == 422


async def test_a_generator_looping_is_throttled_with_a_retry_delay(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = await sign_in(client)

    async def refuse(self: ValidateThrottle, actor: UserId) -> None:
        raise TooManyRequestsError("too many", 30)

    monkeypatch.setattr(ValidateThrottle, "check", refuse)
    checked = await client.post(
        VALIDATE, headers=headers, json={"os_target": "ubuntu", "steps": [package("nginx")]}
    )

    assert checked.status_code == 429


async def test_a_published_version_lists_what_its_target_must_provide(
    client: httpx.AsyncClient,
) -> None:
    headers = await sign_in(client)

    created = await client.post(
        PLAYBOOKS,
        headers=headers,
        json={"title": "Needs a token", "os_target": "ubuntu", "steps": [NEEDS_A_TOKEN]},
    )

    assert created.status_code == 201, created.text
    assert created.json()["current_version"]["required_variables"] == ["API_TOKEN"]
