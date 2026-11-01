"""`SPEED_AND_SIGHT_SPEC.md` SS1-SS6: a warm pull reads no bytes from Postgres, skips no check."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from src.app.core.di.container import make_container
from tests.conftest import settings_for
from tests.e2e.test_blob_store import statements
from tests.e2e.test_pull import PLAYBOOKS, publish, sign_in

if TYPE_CHECKING:
    import httpx

pytestmark = pytest.mark.integration

__all__ = ["statements"]


async def test_a_second_pull_serves_the_same_bytes_without_reading_blobs(
    client: httpx.AsyncClient, statements: list[str]
) -> None:
    headers = await sign_in(client)
    _, version_id = await publish(client, headers)
    first = await client.get(f"/pull/{version_id}")
    statements.clear()

    second = await client.get(f"/pull/{version_id}")

    assert (second.status_code, second.content, second.headers["etag"]) == (
        200,
        first.content,
        first.headers["etag"],
    )
    assert [s for s in statements if "blobs" in s] == []


async def test_a_warm_cache_never_answers_instead_of_a_check(client: httpx.AsyncClient) -> None:
    headers = await sign_in(client)
    hidden_id, hidden_version = await publish(client, headers)
    deleted_id, deleted_version = await publish(client, headers)
    for version_id in (hidden_version, deleted_version):
        assert (await client.get(f"/pull/{version_id}")).status_code == 200

    hidden = await client.patch(
        f"{PLAYBOOKS}/{hidden_id}/access", headers=headers, json={"visibility": "private"}
    )
    deleted = await client.post(
        f"{PLAYBOOKS}/{deleted_id}/delete", headers=headers, json={"confirm_title": "Nginx"}
    )

    assert (hidden.status_code, deleted.status_code) == (200, 204)
    assert (await client.get(f"/pull/{hidden_version}")).status_code == 404
    assert (await client.get(f"/pull/{deleted_version}")).status_code == 410


async def test_the_engine_turns_server_side_prepared_statements_off(
    migrated_url: str, redis_endpoint: tuple[str, int]
) -> None:
    host, port = redis_endpoint
    container = make_container(settings_for(migrated_url, redis_host=host, redis_port=port))
    try:
        engine = await container.get(AsyncEngine)
        async with engine.connect() as connection:
            raw = await connection.get_raw_connection()
            threshold = getattr(raw.driver_connection, "prepare_threshold", 5)
    finally:
        await container.close()

    assert threshold is None
