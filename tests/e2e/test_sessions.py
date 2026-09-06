"""Listing and revoking sessions over HTTP, against a real database."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.e2e.conftest import AUTH, EMAIL, ME, PASSWORD, registration

if TYPE_CHECKING:
    import httpx

pytestmark = pytest.mark.integration

SESSIONS = f"{AUTH}/sessions"
PHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)"


async def register(client: httpx.AsyncClient, **overrides: object) -> httpx.Response:
    return await client.post(f"{AUTH}/register", json=registration(**overrides))


def bearer(response: httpx.Response) -> dict[str, str]:
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


class TestListing:
    async def test_it_lists_the_session_it_was_called_with(self, client: httpx.AsyncClient) -> None:
        headers = bearer(await register(client))

        listed = await client.get(SESSIONS, headers=headers)

        assert listed.status_code == 200
        assert len(listed.json()) == 1
        assert listed.json()[0]["is_current"] is True

    async def test_it_records_the_user_agent(self, client: httpx.AsyncClient) -> None:
        """The only handle a user has on "which one is my phone"."""
        created = await client.post(
            f"{AUTH}/register", json=registration(), headers={"user-agent": PHONE}
        )

        listed = await client.get(SESSIONS, headers=bearer(created))

        assert listed.json()[0]["user_agent"] == PHONE

    async def test_a_second_device_shows_up_and_is_not_current(
        self, client: httpx.AsyncClient, bare_client: httpx.AsyncClient
    ) -> None:
        headers = bearer(await register(client))
        async with bare_client as bare:
            await bare.post(
                f"{AUTH}/login",
                json={"email": EMAIL, "password": PASSWORD},
                headers={"user-agent": PHONE},
            )

        listed = (await client.get(SESSIONS, headers=headers)).json()

        assert len(listed) == 2
        assert sum(1 for session in listed if session["is_current"]) == 1

    async def test_it_needs_authentication(self, bare_client: httpx.AsyncClient) -> None:
        async with bare_client as bare:
            assert (await bare.get(SESSIONS)).status_code == 401

    async def test_a_revoked_session_disappears(self, client: httpx.AsyncClient) -> None:
        headers = bearer(await register(client))
        await client.post(f"{AUTH}/logout-all", headers=headers)

        second = await client.post(f"{AUTH}/login", json={"email": EMAIL, "password": PASSWORD})

        listed = await client.get(SESSIONS, headers=bearer(second))
        assert len(listed.json()) == 1


class TestRevoking:
    async def test_it_ends_another_device(
        self, client: httpx.AsyncClient, bare_client: httpx.AsyncClient
    ) -> None:
        headers = bearer(await register(client))
        async with bare_client as bare:
            await bare.post(
                f"{AUTH}/login",
                json={"email": EMAIL, "password": PASSWORD},
                headers={"user-agent": PHONE},
            )
            listed = (await client.get(SESSIONS, headers=headers)).json()
            other = next(session for session in listed if not session["is_current"])

            killed = await client.delete(f"{SESSIONS}/{other['jti']}", headers=headers)

            assert killed.status_code == 204
            assert (await bare.post(f"{AUTH}/refresh")).status_code == 401

    async def test_the_surviving_session_still_works(
        self, client: httpx.AsyncClient, bare_client: httpx.AsyncClient
    ) -> None:
        headers = bearer(await register(client))
        async with bare_client as bare:
            await bare.post(f"{AUTH}/login", json={"email": EMAIL, "password": PASSWORD})
            listed = (await client.get(SESSIONS, headers=headers)).json()
            other = next(session for session in listed if not session["is_current"])
            await client.delete(f"{SESSIONS}/{other['jti']}", headers=headers)

        assert (await client.post(f"{AUTH}/refresh")).status_code == 200

    async def test_another_users_session_cannot_be_revoked(
        self, client: httpx.AsyncClient, bare_client: httpx.AsyncClient
    ) -> None:
        """The whole reason ownership is part of the predicate rather than a later check."""
        mine = bearer(await register(client))
        async with bare_client as bare:
            victim = await bare.post(
                f"{AUTH}/register",
                json=registration(email="victim@example.com", username="victim"),
            )
            their_session = (await bare.get(SESSIONS, headers=bearer(victim))).json()[0]

            refused = await client.delete(f"{SESSIONS}/{their_session['jti']}", headers=mine)

            assert refused.status_code == 404
            assert (await bare.get(ME, headers=bearer(victim))).status_code == 200

    async def test_an_unknown_session_answers_the_same_404(self, client: httpx.AsyncClient) -> None:
        headers = bearer(await register(client))

        response = await client.delete(
            f"{SESSIONS}/00000000-0000-4000-8000-000000000000", headers=headers
        )

        assert response.status_code == 404
        assert response.json()["error"]["code"] == "session_not_found"

    async def test_revoking_the_same_session_twice_is_a_404(
        self, client: httpx.AsyncClient, bare_client: httpx.AsyncClient
    ) -> None:
        headers = bearer(await register(client))
        async with bare_client as bare:
            await bare.post(f"{AUTH}/login", json={"email": EMAIL, "password": PASSWORD})
        listed = (await client.get(SESSIONS, headers=headers)).json()
        other = next(session for session in listed if not session["is_current"])
        await client.delete(f"{SESSIONS}/{other['jti']}", headers=headers)

        again = await client.delete(f"{SESSIONS}/{other['jti']}", headers=headers)

        assert again.status_code == 404

    async def test_a_malformed_jti_is_refused(self, client: httpx.AsyncClient) -> None:
        headers = bearer(await register(client))

        response = await client.delete(f"{SESSIONS}/not-a-uuid", headers=headers)

        assert response.status_code == 401
