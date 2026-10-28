"""Signing in with an emailed code over HTTP, against a real database and Redis."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from redis import Redis

from tests.e2e.conftest import AUTH, EMAIL, ME, registration

if TYPE_CHECKING:
    import httpx

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

REQUEST = f"{AUTH}/otp/request"
VERIFY = f"{AUTH}/otp/verify"


async def request_code(client: httpx.AsyncClient, email: str = EMAIL) -> httpx.Response:
    return await client.post(REQUEST, json={"email": email})


async def verify(client: httpx.AsyncClient, code: str, email: str = EMAIL) -> httpx.Response:
    return await client.post(VERIFY, json={"email": email, "code": code})


def lift_the_throttle(redis_endpoint: tuple[str, int]) -> None:
    """Removes the per-account pause and the per-IP windows, and **only** those. Password login
    shares them (D10), and the pause starts at the fifth failure - the same number the code's
    budget runs out at - so without this the sixth request is refused by the throttle and a test
    could not tell a destroyed code from a paused account."""
    host, port = redis_endpoint
    client = Redis(host=host, port=port)
    try:
        for pattern in ("authn:*", "rl:*"):
            for key in client.scan_iter(match=pattern):
                client.delete(key)
    finally:
        client.close()


def wrong_for(code: str) -> str:
    return "000000" if code != "000000" else "111111"


async def test_the_mailed_code_signs_the_owner_in_and_works_exactly_once(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    await client.post(f"{AUTH}/register", json=registration())
    assert (await request_code(client)).status_code == 202
    code = mailbox.last_code()

    signed_in = await verify(client, code)

    assert signed_in.status_code == 200
    me = await client.get(
        ME, headers={"Authorization": f"Bearer {signed_in.json()['access_token']}"}
    )
    assert me.status_code == 200
    assert me.json()["email_verified_at"] is not None
    assert "refresh" in signed_in.headers.get("set-cookie", "").lower()
    assert (await verify(client, code)).status_code == 401


async def test_every_address_gets_the_same_202_and_only_a_registered_one_gets_mail(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    await client.post(f"{AUTH}/register", json=registration())
    mailbox.messages.clear()

    unknown = await request_code(client, "nobody@example.com")
    malformed = await request_code(client, "not an address")
    known = await request_code(client)

    assert (unknown.status_code, malformed.status_code, known.status_code) == (202, 202, 202)
    assert unknown.content == malformed.content == known.content
    assert len(mailbox.codes) == 1


def lift_the_account_block(endpoint: tuple[str, int]) -> None:
    """The throttle and the budget overlap at five, so over HTTP the throttle answers first.
    Its pause after five failures is one second, though, so it ends and guessing resumes: the
    code's own budget is the only bound that does not expire, and it can only be seen once the
    throttle is out of the way."""
    host, port = endpoint
    cache = Redis(host=host, port=port)
    try:
        for key in cache.scan_iter("authn:login:block:*"):
            cache.delete(key)
    finally:
        cache.close()


async def test_five_wrong_guesses_destroy_the_code_even_after_the_throttle_lets_go(
    client: httpx.AsyncClient, mailbox: Mailbox, redis_endpoint: tuple[str, int]
) -> None:
    """The property that bounds guessing, shown through the whole stack: a million codes, and
    an attacker gets five tries at one of them however patient they are."""
    await client.post(f"{AUTH}/register", json=registration())
    await request_code(client)
    code = mailbox.last_code()

    for _ in range(5):
        assert (await verify(client, wrong_for(code))).status_code == 401
    assert (await verify(client, code)).status_code == 429

    lift_the_account_block(redis_endpoint)

    assert (await verify(client, code)).status_code == 401


async def test_an_unknown_address_and_a_wrong_code_answer_identically(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    await client.post(f"{AUTH}/register", json=registration())
    await request_code(client)

    wrong_code = await verify(client, wrong_for(mailbox.last_code()))
    no_account = await verify(client, "123456", email="nobody@example.com")

    assert wrong_code.status_code == no_account.status_code == 401
    assert wrong_code.json() == no_account.json()
