"""Deactivation and reactivation over HTTP, against a real database and Redis."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.e2e.conftest import AUTH, EMAIL, ME, PASSWORD, USERNAME, registration

if TYPE_CHECKING:
    import httpx

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

USERS = "/api/v1/users"


async def register(client: httpx.AsyncClient, **overrides: object) -> httpx.Response:
    return await client.post(f"{AUTH}/register", json=registration(**overrides))


def bearer(response: httpx.Response) -> dict[str, str]:
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def deactivate(client: httpx.AsyncClient, headers: dict[str, str]) -> httpx.Response:
    return await client.post(f"{USERS}/me/deactivate", headers=headers, json={"password": PASSWORD})


class TestDeactivation:
    async def test_it_ends_every_session_at_once(self, client: httpx.AsyncClient) -> None:
        headers = bearer(await register(client))

        assert (await deactivate(client, headers)).status_code == 204

        assert (await client.get(ME, headers=headers)).status_code == 401
        assert (await client.post(f"{AUTH}/refresh")).status_code == 401

    async def test_the_account_can_no_longer_log_in(self, client: httpx.AsyncClient) -> None:
        headers = bearer(await register(client))
        await deactivate(client, headers)

        response = await client.post(f"{AUTH}/login", json={"email": EMAIL, "password": PASSWORD})

        assert response.status_code == 401

    async def test_a_wrong_password_cannot_deactivate(self, client: httpx.AsyncClient) -> None:
        """A stolen access token must not be enough to lose somebody their account."""
        headers = bearer(await register(client))

        response = await client.post(
            f"{USERS}/me/deactivate", headers=headers, json={"password": "not-the-password"}
        )

        assert response.status_code == 401
        assert (await client.get(ME, headers=headers)).status_code == 200

    async def test_it_requires_authentication(self, bare_client: httpx.AsyncClient) -> None:
        async with bare_client as bare:
            response = await bare.post(f"{USERS}/me/deactivate", json={"password": PASSWORD})

            assert response.status_code == 401

    async def test_the_public_profile_disappears(self, client: httpx.AsyncClient) -> None:
        headers = bearer(await register(client))

        await deactivate(client, headers)

        assert (await client.get(f"{USERS}/{USERNAME}")).status_code == 404

    async def test_the_handle_stays_reserved_while_deactivated(
        self, client: httpx.AsyncClient, bare_client: httpx.AsyncClient
    ) -> None:
        """The row still holds it, so somebody else cannot take the identity during grace."""
        headers = bearer(await register(client))
        await deactivate(client, headers)

        async with bare_client as bare:
            taken = await bare.post(
                f"{AUTH}/register", json=registration(email="other@example.com")
            )

            assert taken.status_code == 409


class TestReactivation:
    async def test_a_login_attempt_mails_a_restore_link(
        self, client: httpx.AsyncClient, bare_client: httpx.AsyncClient, mailbox: Mailbox
    ) -> None:
        headers = bearer(await register(client))
        await deactivate(client, headers)
        before = len(mailbox.links)

        async with bare_client as bare:
            await bare.post(f"{AUTH}/login", json={"email": EMAIL, "password": PASSWORD})

        assert len(mailbox.links) == before + 1

    async def test_the_link_restores_the_account(
        self, client: httpx.AsyncClient, bare_client: httpx.AsyncClient, mailbox: Mailbox
    ) -> None:
        headers = bearer(await register(client))
        await deactivate(client, headers)

        async with bare_client as bare:
            await bare.post(f"{AUTH}/login", json={"email": EMAIL, "password": PASSWORD})
            restored = await bare.post(
                f"{AUTH}/reactivate/confirm", json={"token": mailbox.last_token()}
            )

            assert restored.status_code == 204
            revived = await bare.post(f"{AUTH}/login", json={"email": EMAIL, "password": PASSWORD})
            assert revived.status_code == 200

    async def test_the_response_is_identical_for_deactivated_and_unknown(
        self, client: httpx.AsyncClient, bare_client: httpx.AsyncClient
    ) -> None:
        """The whole point of mailing the offer: the reply must give nothing away."""
        headers = bearer(await register(client))
        await deactivate(client, headers)

        async with bare_client as bare:
            deactivated = await bare.post(
                f"{AUTH}/login", json={"email": EMAIL, "password": PASSWORD}
            )
            unknown = await bare.post(
                f"{AUTH}/login", json={"email": "nobody@example.com", "password": PASSWORD}
            )

        assert deactivated.status_code == unknown.status_code == 401
        assert deactivated.content == unknown.content
        assert deactivated.json()["error"]["code"] == "invalid_credentials"

    async def test_a_second_attempt_inside_the_cooldown_mails_nothing(
        self, client: httpx.AsyncClient, bare_client: httpx.AsyncClient, mailbox: Mailbox
    ) -> None:
        """Otherwise anyone knowing a deactivated address could flood that mailbox."""
        headers = bearer(await register(client))
        await deactivate(client, headers)

        async with bare_client as bare:
            await bare.post(f"{AUTH}/login", json={"email": EMAIL, "password": PASSWORD})
            after_first = len(mailbox.links)
            await bare.post(f"{AUTH}/login", json={"email": EMAIL, "password": PASSWORD})

            assert len(mailbox.links) == after_first

    async def test_an_active_account_is_never_offered_reactivation(
        self, client: httpx.AsyncClient, mailbox: Mailbox
    ) -> None:
        await register(client)
        before = len(mailbox.links)

        await client.post(f"{AUTH}/login", json={"email": EMAIL, "password": "wrong-password"})

        assert len(mailbox.links) == before

    async def test_the_same_link_cannot_be_used_twice(
        self, client: httpx.AsyncClient, bare_client: httpx.AsyncClient, mailbox: Mailbox
    ) -> None:
        headers = bearer(await register(client))
        await deactivate(client, headers)

        async with bare_client as bare:
            await bare.post(f"{AUTH}/login", json={"email": EMAIL, "password": PASSWORD})
            token = mailbox.last_token()
            await bare.post(f"{AUTH}/reactivate/confirm", json={"token": token})

            replayed = await bare.post(f"{AUTH}/reactivate/confirm", json={"token": token})

            assert replayed.status_code == 401

    async def test_an_unknown_token_is_refused(self, client: httpx.AsyncClient) -> None:
        response = await client.post(f"{AUTH}/reactivate/confirm", json={"token": "made-up"})

        assert response.status_code == 401

    async def test_a_reset_token_cannot_reactivate(
        self, client: httpx.AsyncClient, bare_client: httpx.AsyncClient, mailbox: Mailbox
    ) -> None:
        """Purposes are namespaced, so one kind of link cannot do another's job."""
        await register(client)
        async with bare_client as bare:
            await bare.post(f"{AUTH}/password/forgot", json={"email": EMAIL})

            misused = await bare.post(
                f"{AUTH}/reactivate/confirm", json={"token": mailbox.last_token()}
            )

            assert misused.status_code == 401
