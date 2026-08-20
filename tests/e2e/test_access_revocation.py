"""Access-token revocation over HTTP, against a real database and a real Redis."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    import httpx

from tests.e2e.conftest import registration

pytestmark = pytest.mark.integration

EMAIL = "user@example.com"
PASSWORD = "correct-horse"
AUTH = "/api/v1/auth"
ME = "/api/v1/users/me"


async def register(client: httpx.AsyncClient) -> httpx.Response:
    return await client.post(f"{AUTH}/register", json=registration())


def bearer(response: httpx.Response) -> dict[str, str]:
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def test_the_access_token_dies_with_the_logout_that_presented_it(
    client: httpx.AsyncClient,
) -> None:
    """Before the denylist this kept working for the remainder of its 15 minutes, which
    reads as a bug to anyone who just pressed sign out."""
    headers = bearer(await register(client))
    assert (await client.get(ME, headers=headers)).status_code == 200

    assert (await client.post(f"{AUTH}/logout", headers=headers)).status_code == 204

    assert (await client.get(ME, headers=headers)).status_code == 401


async def test_logout_all_kills_the_presented_token_too(client: httpx.AsyncClient) -> None:
    headers = bearer(await register(client))

    assert (await client.post(f"{AUTH}/logout-all", headers=headers)).status_code == 204

    assert (await client.get(ME, headers=headers)).status_code == 401


async def test_a_second_session_is_unaffected_by_the_first_logging_out(
    client: httpx.AsyncClient, bare_client: httpx.AsyncClient
) -> None:
    """Only the presented token is denylisted, so one device signing out must not sign the
    other one out as a side effect."""
    first = bearer(await register(client))
    second = bearer(
        await bare_client.post(f"{AUTH}/login", json={"email": EMAIL, "password": PASSWORD})
    )

    await client.post(f"{AUTH}/logout", headers=first)

    assert (await bare_client.get(ME, headers=second)).status_code == 200


async def test_logging_out_without_any_credentials_still_succeeds(
    bare_client: httpx.AsyncClient,
) -> None:
    assert (await bare_client.post(f"{AUTH}/logout")).status_code == 204
