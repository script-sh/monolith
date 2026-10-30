"""Explaining a version over HTTP with the offline explainer (`EXPLAIN_SPEC.md`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.e2e.test_generation import STATUS
from tests.e2e.test_pull import publish, sign_in

if TYPE_CHECKING:
    import httpx

pytestmark = pytest.mark.integration


def explain_path(version_id: str) -> str:
    return f"/api/v1/versions/{version_id}/explain"


async def test_a_version_is_explained_once_and_then_served_from_the_cache(
    generating: httpx.AsyncClient,
) -> None:
    headers = await sign_in(generating)
    _, version_id = await publish(generating, headers)

    first = await generating.post(explain_path(version_id), headers=headers)
    second = await generating.post(explain_path(version_id), headers=headers)
    status = await generating.get(STATUS, headers=headers)

    assert first.status_code == 200, first.text
    assert first.json()["cached"] is False
    assert [step["index"] for step in first.json()["steps"]] == [0]
    assert "nginx" in first.json()["steps"][0]["text"]
    assert second.json()["cached"] is True
    assert second.json()["remaining"] is None
    assert status.json()["used"] == 1


async def test_someone_elses_version_is_forbidden_and_costs_nothing(
    generating: httpx.AsyncClient,
) -> None:
    owner = await sign_in(generating)
    _, version_id = await publish(generating, owner)
    stranger = await sign_in(generating, email="stranger@example.com", username="stranger")

    answered = await generating.post(explain_path(version_id), headers=stranger)

    assert answered.status_code == 403
    assert (await generating.get(STATUS, headers=stranger)).json()["used"] == 0


async def test_without_a_provider_explaining_is_disabled(client: httpx.AsyncClient) -> None:
    headers = await sign_in(client)
    _, version_id = await publish(client, headers)

    answered = await client.post(explain_path(version_id), headers=headers)

    assert answered.status_code == 503
    assert answered.json()["error"]["code"] == "generation_disabled"
