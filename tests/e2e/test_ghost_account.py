"""The ghost is a live row in the production users table with a NULL password.

Every credential path already refuses it for a structural reason rather than a special case,
which is why it needs no is_system column - but "already refuses it" was a chain of reasoning
about six code paths, and reasoning is not a regression test. A future change to any of those
paths could hand out a session for an account that owns other people's published content.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.e2e.conftest import AUTH, registration

if TYPE_CHECKING:
    import httpx

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

GHOST_EMAIL = "ghost@ghost.invalid"
GHOST_USERNAME = "ghost"


class TestTheGhostCannotBeUsed:
    async def test_logging_in_as_the_ghost_gets_the_blind_401(
        self, client: httpx.AsyncClient
    ) -> None:
        """It has no password hash, so the login path runs its dummy verify and answers
        exactly as it would for an address nobody has registered."""
        response = await client.post(
            f"{AUTH}/login", json={"email": GHOST_EMAIL, "password": "anything at all"}
        )

        assert response.status_code == 401
        assert response.json()["error"]["code"] == "invalid_credentials"

    async def test_a_password_reset_for_the_ghost_mails_nothing(
        self, client: httpx.AsyncClient, mailbox: Mailbox
    ) -> None:
        """The reset flow short-circuits on an account with no password, so there is no link
        to intercept - and the address is a .invalid domain that could never receive one."""
        response = await client.post(f"{AUTH}/password/forgot", json={"email": GHOST_EMAIL})

        assert response.status_code == 202
        assert mailbox.links == []

    async def test_the_handle_cannot_be_registered(self, client: httpx.AsyncClient) -> None:
        """Reserved, so nobody can take the name and inherit what departing users left."""
        response = await client.post(f"{AUTH}/register", json=registration(username=GHOST_USERNAME))

        assert response.status_code == 409
        assert response.json()["error"]["code"] == "username_reserved"

    async def test_a_confusable_of_the_handle_cannot_be_registered(
        self, client: httpx.AsyncClient
    ) -> None:
        """`gh0st` folds to the same skeleton, and the seed occupies it - otherwise somebody
        could pass for the account that holds other people's published playbooks."""
        response = await client.post(f"{AUTH}/register", json=registration(username="gh0st"))

        assert response.status_code == 409

    async def test_its_public_profile_is_served_like_any_other(
        self, client: httpx.AsyncClient
    ) -> None:
        """Correct and desirable: a reader following a reassigned playbook should be able to
        see who holds it now."""
        response = await client.get(f"/api/v1/users/{GHOST_USERNAME}")

        assert response.status_code == 200
        assert response.json()["username"] == GHOST_USERNAME

    async def test_check_email_reports_it_as_taken(self, client: httpx.AsyncClient) -> None:
        """Harmless: the address is not guessable and cannot receive mail, and answering
        otherwise would mean special-casing a row in a path that must stay uniform."""
        response = await client.post(f"{AUTH}/check-email", json={"email": GHOST_EMAIL})

        assert response.status_code == 200
        assert response.json()["exists"] is True

    async def test_a_real_account_still_receives_its_reset_link(
        self, client: httpx.AsyncClient, mailbox: Mailbox
    ) -> None:
        """So that the assertion above is about the ghost and not about a broken mailbox."""
        await client.post(f"{AUTH}/register", json=registration())

        await client.post(f"{AUTH}/password/forgot", json={"email": registration()["email"]})

        assert mailbox.links
