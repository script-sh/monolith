"""`PUT /users/me/onboarding-intent` (ORGANIZATIONS_SPEC D22, CP10): it overwrites, the profile
returns the last value, and anything outside the three answers one code."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.e2e.conftest import ME, registration

if TYPE_CHECKING:
    import httpx

pytestmark = pytest.mark.integration

INTENT = "/api/v1/users/me/onboarding-intent"


async def sign_up(client: httpx.AsyncClient) -> dict[str, str]:
    created = await client.post("/api/v1/auth/register", json=registration())
    return {"Authorization": f"Bearer {created.json()['access_token']}"}


async def test_the_last_answer_wins_and_the_profile_returns_it(client: httpx.AsyncClient) -> None:
    headers = await sign_up(client)
    assert (await client.get(ME, headers=headers)).json()["onboarding_intent"] is None

    first = await client.put(INTENT, headers=headers, json={"intent": "solo"})
    second = await client.put(INTENT, headers=headers, json={"intent": "company"})

    assert first.status_code == 200
    assert second.json()["onboarding_intent"] == "company"
    assert (await client.get(ME, headers=headers)).json()["onboarding_intent"] == "company"


@pytest.mark.parametrize("value", ["enterprise", "", "SOLO", "solo "])
async def test_a_value_outside_the_three_changes_nothing(
    client: httpx.AsyncClient, value: str
) -> None:
    headers = await sign_up(client)
    await client.put(INTENT, headers=headers, json={"intent": "team"})

    refused = await client.put(INTENT, headers=headers, json={"intent": value})

    assert (refused.status_code, refused.json()["error"]["code"]) == (
        422,
        "invalid_onboarding_intent",
    )
    assert (await client.get(ME, headers=headers)).json()["onboarding_intent"] == "team"
