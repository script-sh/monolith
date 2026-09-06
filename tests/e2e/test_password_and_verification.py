"""Verification, reset and change of a password over HTTP, against a real DB and Redis."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    import httpx

    from tests.e2e.conftest import Mailbox

from tests.e2e.conftest import registration

pytestmark = pytest.mark.integration

EMAIL = "user@example.com"
PASSWORD = "correct-horse"
NEW_PASSWORD = "battery-staple-9"
AUTH = "/api/v1/auth"
ME = "/api/v1/users/me"


async def register(client: httpx.AsyncClient) -> httpx.Response:
    return await client.post(f"{AUTH}/register", json=registration())


def bearer(response: httpx.Response) -> dict[str, str]:
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def login(client: httpx.AsyncClient, password: str) -> httpx.Response:
    return await client.post(f"{AUTH}/login", json={"email": EMAIL, "password": password})


class TestEmailVerification:
    async def test_a_new_account_starts_unverified(self, client: httpx.AsyncClient) -> None:
        headers = bearer(await register(client))

        me = await client.get(ME, headers=headers)

        assert me.json()["email_verified_at"] is None

    async def test_the_mailed_link_verifies_the_address(
        self, client: httpx.AsyncClient, mailbox: Mailbox
    ) -> None:
        headers = bearer(await register(client))
        assert (
            await client.post(f"{AUTH}/verify-email/request", headers=headers)
        ).status_code == 202
        token = mailbox.last_token()

        confirmed = await client.post(f"{AUTH}/verify-email/confirm", json={"token": token})

        assert confirmed.status_code == 204
        assert (await client.get(ME, headers=headers)).json()["email_verified_at"] is not None

    async def test_the_same_link_cannot_be_used_twice(
        self, client: httpx.AsyncClient, mailbox: Mailbox
    ) -> None:
        """Single use is what keeps a leaked link from being replayed later."""
        headers = bearer(await register(client))
        await client.post(f"{AUTH}/verify-email/request", headers=headers)
        token = mailbox.last_token()
        await client.post(f"{AUTH}/verify-email/confirm", json={"token": token})

        replayed = await client.post(f"{AUTH}/verify-email/confirm", json={"token": token})

        assert replayed.status_code == 401

    async def test_an_unknown_token_is_refused(self, client: httpx.AsyncClient) -> None:
        response = await client.post(f"{AUTH}/verify-email/confirm", json={"token": "made-up"})

        assert response.status_code == 401

    async def test_a_verification_token_cannot_reset_a_password(
        self, client: httpx.AsyncClient, mailbox: Mailbox
    ) -> None:
        """Purposes are namespaced, so a link for one action is useless for the other."""
        headers = bearer(await register(client))
        await client.post(f"{AUTH}/verify-email/request", headers=headers)
        token = mailbox.last_token()

        misused = await client.post(
            f"{AUTH}/password/reset", json={"token": token, "new_password": NEW_PASSWORD}
        )

        assert misused.status_code == 401


class TestPasswordReset:
    async def test_the_mailed_link_sets_a_new_password(
        self,
        client: httpx.AsyncClient,
        bare_client: httpx.AsyncClient,
        mailbox: Mailbox,
    ) -> None:
        await register(client)
        requested = await bare_client.post(f"{AUTH}/password/forgot", json={"email": EMAIL})
        assert requested.status_code == 202
        token = mailbox.last_token()

        reset = await bare_client.post(
            f"{AUTH}/password/reset", json={"token": token, "new_password": NEW_PASSWORD}
        )

        assert reset.status_code == 204
        assert (await login(bare_client, NEW_PASSWORD)).status_code == 200
        assert (await login(bare_client, PASSWORD)).status_code == 401

    async def test_an_unknown_address_answers_the_same_as_a_known_one(
        self, bare_client: httpx.AsyncClient
    ) -> None:
        known = await bare_client.post(f"{AUTH}/password/forgot", json={"email": EMAIL})
        unknown = await bare_client.post(
            f"{AUTH}/password/forgot", json={"email": "nobody@example.com"}
        )

        assert known.status_code == unknown.status_code == 202
        assert known.content == unknown.content

    async def test_a_malformed_address_answers_the_same_way(
        self, bare_client: httpx.AsyncClient
    ) -> None:
        """A 422 here would reveal which inputs are even worth trying."""
        response = await bare_client.post(f"{AUTH}/password/forgot", json={"email": "not-an-email"})

        assert response.status_code == 202

    async def test_a_reset_ends_every_existing_session(
        self,
        client: httpx.AsyncClient,
        bare_client: httpx.AsyncClient,
        mailbox: Mailbox,
    ) -> None:
        headers = bearer(await register(client))
        await bare_client.post(f"{AUTH}/password/forgot", json={"email": EMAIL})
        token = mailbox.last_token()

        await bare_client.post(
            f"{AUTH}/password/reset", json={"token": token, "new_password": NEW_PASSWORD}
        )

        assert (await client.post(f"{AUTH}/refresh")).status_code == 401
        assert (await client.get(ME, headers=headers)).status_code in (200, 401)

    async def test_a_second_request_inside_the_cooldown_sends_nothing(
        self,
        bare_client: httpx.AsyncClient,
        client: httpx.AsyncClient,
        mailbox: Mailbox,
    ) -> None:
        """Without a cooldown, anyone knowing an address could flood that mailbox."""
        await register(client)
        # Counted as a delta: registering already mails a verification link.
        before = len(mailbox.links)
        await bare_client.post(f"{AUTH}/password/forgot", json={"email": EMAIL})
        after_first = len(mailbox.links)
        await bare_client.post(f"{AUTH}/password/forgot", json={"email": EMAIL})

        assert after_first - before == 1
        assert len(mailbox.links) == after_first


class TestPasswordChange:
    async def test_it_replaces_the_password(self, client: httpx.AsyncClient) -> None:
        headers = bearer(await register(client))

        changed = await client.post(
            f"{AUTH}/password/change",
            headers=headers,
            json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        )

        assert changed.status_code == 204
        assert (await login(client, NEW_PASSWORD)).status_code == 200

    async def test_a_wrong_current_password_is_refused(self, client: httpx.AsyncClient) -> None:
        """Being authenticated is not enough: a stolen access token must not be able to take
        the account over permanently."""
        headers = bearer(await register(client))

        response = await client.post(
            f"{AUTH}/password/change",
            headers=headers,
            json={"current_password": "not-the-password", "new_password": NEW_PASSWORD},
        )

        assert response.status_code == 401
        assert (await login(client, PASSWORD)).status_code == 200

    async def test_it_cuts_off_the_session_that_changed_it(self, client: httpx.AsyncClient) -> None:
        """The intent is to lock out whoever else holds the session, so the presenting token
        must stop working immediately rather than at expiry."""
        headers = bearer(await register(client))

        await client.post(
            f"{AUTH}/password/change",
            headers=headers,
            json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        )

        assert (await client.get(ME, headers=headers)).status_code == 401

    async def test_it_requires_authentication(self, bare_client: httpx.AsyncClient) -> None:
        response = await bare_client.post(
            f"{AUTH}/password/change",
            json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        )

        assert response.status_code == 401

    async def test_a_weak_new_password_is_rejected(self, client: httpx.AsyncClient) -> None:
        headers = bearer(await register(client))

        response = await client.post(
            f"{AUTH}/password/change",
            headers=headers,
            json={"current_password": PASSWORD, "new_password": "short"},
        )

        assert response.status_code == 422


class TestRegistrationMail:
    async def test_registering_mails_a_verification_link(
        self, client: httpx.AsyncClient, mailbox: Mailbox
    ) -> None:
        """D2: the account is usable immediately, but the address still has to be proven."""
        await register(client)

        assert len(mailbox.links) == 1

    async def test_the_link_from_registration_verifies_the_address(
        self, client: httpx.AsyncClient, mailbox: Mailbox
    ) -> None:
        headers = bearer(await register(client))

        confirmed = await client.post(
            f"{AUTH}/verify-email/confirm", json={"token": mailbox.last_token()}
        )

        assert confirmed.status_code == 204
        assert (await client.get(ME, headers=headers)).json()["email_verified_at"] is not None
