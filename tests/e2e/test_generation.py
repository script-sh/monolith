"""Generation over HTTP with the offline generator (`GENERATION_SPEC.md`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.e2e.conftest import GENERATING_DAILY_LIMIT
from tests.e2e.test_pull import PLAYBOOKS, sign_in

if TYPE_CHECKING:
    import httpx

pytestmark = pytest.mark.integration

GENERATE = f"{PLAYBOOKS}/generate"
STATUS = "/api/v1/generation"
DAILY_LIMIT = GENERATING_DAILY_LIMIT


def ask(description: str, **extra: object) -> dict[str, object]:
    return {"description": description, "os_target": "ubuntu", **extra}


async def test_a_generated_draft_publishes_unchanged_and_is_served(
    generating: httpx.AsyncClient,
) -> None:
    headers = await sign_in(generating)

    drafted = await generating.post(GENERATE, headers=headers, json=ask("nginx with user deploy"))

    assert drafted.status_code == 200, drafted.text
    draft = drafted.json()
    assert draft["ok"] is True
    assert draft["remaining"] == DAILY_LIMIT - 1
    assert all(step["context"] is None for step in draft["steps"])
    created = await generating.post(
        PLAYBOOKS,
        headers=headers,
        json={"title": draft["title"], "os_target": "ubuntu", "steps": draft["steps"]},
    )
    assert created.status_code == 201, created.text
    pulled = await generating.get(f"/pull/{created.json()['current_version']['id']}")
    assert pulled.status_code == 200
    assert "nginx" in pulled.text


async def test_a_refinement_sends_the_draft_back_and_keeps_it(
    generating: httpx.AsyncClient,
) -> None:
    headers = await sign_in(generating)
    current = [{"payload": {"module": "package", "name": "vim"}}]

    drafted = await generating.post(GENERATE, headers=headers, json=ask("add redis", steps=current))

    assert drafted.status_code == 200, drafted.text
    assert drafted.json()["steps"][0]["payload"] == {
        "module": "package",
        "name": "vim",
        "state": "present",
    }


async def test_the_quota_refuses_after_the_limit_and_status_only_reads_it(
    generating: httpx.AsyncClient,
) -> None:
    headers = await sign_in(generating)
    for _ in range(DAILY_LIMIT):
        assert (await generating.post(GENERATE, headers=headers, json=ask("git"))).is_success

    refused = await generating.post(GENERATE, headers=headers, json=ask("git"))
    first = (await generating.get(STATUS, headers=headers)).json()
    second = (await generating.get(STATUS, headers=headers)).json()

    assert refused.status_code == 429
    assert int(refused.headers["retry-after"]) > 0
    assert (
        first
        == second
        == {
            "available": True,
            "daily_limit": DAILY_LIMIT,
            "used": DAILY_LIMIT,
            "source": "platform",
            "model": "fake",
        }
    )
    other = await sign_in(generating, email="other@example.com", username="other")
    assert (await generating.get(STATUS, headers=other)).json()["used"] == 0


@pytest.mark.parametrize(
    ("description", "code"),
    [("please refuse this", "generation_refused"), ("malformed", "generation_failed")],
)
async def test_refusals_and_failures_blame_the_description(
    generating: httpx.AsyncClient, description: str, code: str
) -> None:
    headers = await sign_in(generating)

    answered = await generating.post(GENERATE, headers=headers, json=ask(description))

    assert answered.status_code == 422
    error = answered.json()["error"]
    assert error["code"] == code
    assert [field["field"] for field in error["fields"]] == ["description"]


async def test_without_a_provider_generation_says_it_is_disabled(
    client: httpx.AsyncClient,
) -> None:
    headers = await sign_in(client)

    status = await client.get(STATUS, headers=headers)
    answered = await client.post(GENERATE, headers=headers, json=ask("nginx"))

    assert status.json()["available"] is False
    assert answered.status_code == 503
    assert answered.json()["error"]["code"] == "generation_disabled"


async def test_generation_needs_an_owner(client: httpx.AsyncClient) -> None:
    assert (await client.post(GENERATE, json=ask("nginx"))).status_code == 401
    assert (await client.get(STATUS)).status_code == 401


async def test_a_chat_too_long_is_refused_before_it_costs_a_generation(
    generating: httpx.AsyncClient,
) -> None:
    """REFINE_CHAT_SPEC C3: bounded before the quota is spent."""
    headers = await sign_in(generating)
    turns = [{"role": "user", "content": "more"} for _ in range(13)]

    refused = await generating.post(
        GENERATE, headers=headers, json={**ask("git"), "history": turns}
    )
    status = (await generating.get(STATUS, headers=headers)).json()

    assert refused.status_code == 422
    assert status["used"] == 0


async def test_a_chat_turn_reaches_the_generator(generating: httpx.AsyncClient) -> None:
    headers = await sign_in(generating)
    history = [
        {"role": "user", "content": "install git"},
        {"role": "assistant", "content": "Installed git."},
    ]

    answered = await generating.post(
        GENERATE, headers=headers, json={**ask("add redis"), "history": history}
    )

    assert answered.status_code == 200, answered.text
