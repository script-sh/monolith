"""Two-factor sign-in over HTTP (`MFA_SPEC.md`)."""

from __future__ import annotations

import time
from base64 import b32decode
from typing import TYPE_CHECKING

import httpx
import pytest

from src.app.bootstrap import create_app
from src.app.core.config.settings import MfaSettings
from src.app.domain.users.mfa import totp
from tests.conftest import settings_for
from tests.e2e.conftest import AUTH, EMAIL, PASSWORD
from tests.e2e.test_pull import sign_in

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from fastapi import FastAPI

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

MFA = f"{AUTH}/mfa"
KEY = "22" * 32


@pytest.fixture
async def mfa(
    app: FastAPI, migrated_url: str, redis_endpoint: tuple[str, int]
) -> AsyncIterator[httpx.AsyncClient]:
    """Depends on `app` for its truncation and flush, then builds one with a key."""
    host, port = redis_endpoint
    settings = settings_for(migrated_url, redis_host=host, redis_port=port)
    configured = create_app(
        settings.model_copy(update={"mfa": MfaSettings(_env_file=None, MFA_KEY=KEY)})
    )
    async with (
        configured.router.lifespan_context(configured),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=configured), base_url="https://testserver"
        ) as opened,
    ):
        yield opened


class Enrolled:
    def __init__(self, secret: str, step: int, recovery_codes: list[str]) -> None:
        self.secret = b32decode(secret + "=" * (-len(secret) % 8))
        self.step = step
        self.recovery_codes = recovery_codes

    def code(self, step: int) -> str:
        return totp.code_at(self.secret, step)


async def enrol(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    proof: dict[str, str] | None = None,
) -> Enrolled:
    started = await client.post(
        f"{MFA}/setup", headers=headers, json=proof or {"password": PASSWORD}
    )
    assert started.status_code == 200, started.text
    secret = started.json()["secret"]
    enrolled = Enrolled(secret, totp.step_at(time.time()), [])
    enabled = await client.post(
        f"{MFA}/enable", headers=headers, json={"code": enrolled.code(enrolled.step)}
    )
    assert enabled.status_code == 200, enabled.text
    enrolled.recovery_codes = enabled.json()["recovery_codes"]
    return enrolled


async def challenge(client: httpx.AsyncClient) -> str:
    started = await client.post(f"{AUTH}/login", json={"email": EMAIL, "password": PASSWORD})
    assert started.status_code == 202, started.text
    assert "set-cookie" not in started.headers
    return str(started.json()["mfa_token"])


async def verify(client: httpx.AsyncClient, token: str, code: str) -> httpx.Response:
    return await client.post(f"{MFA}/verify", json={"mfa_token": token, "code": code})


async def test_both_sign_ins_ask_for_a_code_and_a_used_code_is_refused(
    mfa: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    headers = await sign_in(mfa)
    await mfa.post(f"{AUTH}/verify-email/confirm", json={"token": mailbox.last_token()})
    enrolled = await enrol(mfa, headers)

    token = await challenge(mfa)
    replayed = await verify(mfa, token, enrolled.code(enrolled.step))
    finished = await verify(mfa, token, enrolled.code(enrolled.step + 1))
    await mfa.post(f"{AUTH}/otp/request", json={"email": EMAIL})
    by_mail = await mfa.post(
        f"{AUTH}/otp/verify", json={"email": EMAIL, "code": mailbox.last_code()}
    )

    assert len(enrolled.recovery_codes) == 10
    assert replayed.status_code == 401
    assert replayed.json()["error"]["code"] == "invalid_mfa_code"
    assert finished.status_code == 200, finished.text
    assert "refresh_token=" in finished.headers["set-cookie"]
    assert by_mail.status_code == 202
    assert "set-cookie" not in by_mail.headers


async def test_a_wrong_code_leaves_the_challenge_and_the_fifth_ends_it(
    mfa: httpx.AsyncClient,
) -> None:
    enrolled = await enrol(mfa, await sign_in(mfa))
    token = await challenge(mfa)
    wrong = "000000" if enrolled.code(enrolled.step + 1) != "000000" else "111111"

    first = await verify(mfa, token, wrong)
    for _ in range(4):
        await verify(mfa, token, wrong)
    after = await verify(mfa, token, enrolled.code(enrolled.step + 1))

    assert first.json()["error"]["code"] == "invalid_mfa_code"
    assert after.status_code == 401
    assert after.json()["error"]["code"] == "mfa_challenge_expired"


async def test_a_recovery_code_works_once(mfa: httpx.AsyncClient) -> None:
    enrolled = await enrol(mfa, await sign_in(mfa))
    code = enrolled.recovery_codes[0].upper().replace("-", "")

    first = await verify(mfa, await challenge(mfa), code)
    second = await verify(mfa, await challenge(mfa), code)
    status = await mfa.get(MFA, headers={"Authorization": f"Bearer {first.json()['access_token']}"})

    assert first.status_code == 200, first.text
    assert second.status_code == 401
    assert status.json()["recovery_codes_left"] == 9


async def test_a_password_reset_leaves_the_second_factor_on(
    mfa: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    headers = await sign_in(mfa)
    await mfa.post(f"{AUTH}/verify-email/confirm", json={"token": mailbox.last_token()})
    await enrol(mfa, headers)
    new_password = "a-brand-new-passphrase"

    await mfa.post(f"{AUTH}/password/forgot", json={"email": EMAIL})
    reset = await mfa.post(
        f"{AUTH}/password/reset",
        json={"token": mailbox.last_token(), "new_password": new_password},
    )
    signed = await mfa.post(f"{AUTH}/login", json={"email": EMAIL, "password": new_password})

    assert reset.status_code == 204
    assert signed.status_code == 202


async def test_turning_it_off_costs_a_code(mfa: httpx.AsyncClient) -> None:
    headers = await sign_in(mfa)
    enrolled = await enrol(mfa, headers)

    refused = await mfa.post(f"{MFA}/disable", headers=headers, json={"code": "123456"})
    disabled = await mfa.post(
        f"{MFA}/disable", headers=headers, json={"code": enrolled.recovery_codes[1]}
    )
    signed = await mfa.post(f"{AUTH}/login", json={"email": EMAIL, "password": PASSWORD})

    assert refused.status_code == 422
    assert disabled.status_code == 204
    assert signed.status_code == 200


async def test_without_a_key_setup_and_an_enrolled_sign_in_fail_closed(
    mfa: httpx.AsyncClient, client: httpx.AsyncClient
) -> None:
    """`client` is the same database and Redis with no MFA_KEY."""
    headers = await sign_in(mfa)
    await enrol(mfa, headers)

    setup = await client.post(f"{MFA}/setup", headers=headers, json={"password": PASSWORD})
    signed = await client.post(f"{AUTH}/login", json={"email": EMAIL, "password": PASSWORD})

    assert setup.status_code == 409
    assert signed.status_code == 503
    assert signed.json()["error"]["code"] == "mfa_unavailable"


async def test_setup_without_a_key_is_unavailable(client: httpx.AsyncClient) -> None:
    setup = await client.post(
        f"{MFA}/setup", headers=await sign_in(client), json={"password": PASSWORD}
    )

    assert setup.status_code == 503
    assert setup.json()["error"]["code"] == "mfa_unavailable"


async def test_a_password_alone_cannot_reset_the_block_on_guessed_codes(
    mfa: httpx.AsyncClient,
) -> None:
    """M4: a correct password leaves the account's failures alone while a code is owed, or its
    holder could guess codes for ever, four at a time."""
    enrolled = await enrol(mfa, await sign_in(mfa))
    wrong = "000000" if enrolled.code(enrolled.step + 1) != "000000" else "111111"

    for _ in range(2):
        token = await challenge(mfa)
        for _ in range(4):
            await verify(mfa, token, wrong)
    locked = await mfa.post(f"{AUTH}/login", json={"email": EMAIL, "password": PASSWORD})

    assert locked.status_code == 429


async def test_guessing_codes_at_disable_and_replace_is_throttled_like_a_login(
    mfa: httpx.AsyncClient,
) -> None:
    """W8: a stolen access token could guess authenticator codes here without limit, and a hit
    on replacing the recovery codes is a second factor kept for good."""
    headers = await sign_in(mfa)
    enrolled = await enrol(mfa, headers)
    wrong = "000000" if enrolled.code(enrolled.step + 1) != "000000" else "111111"

    for _ in range(3):
        await mfa.post(f"{MFA}/disable", headers=headers, json={"code": wrong})
    for _ in range(2):
        await mfa.post(f"{MFA}/recovery-codes", headers=headers, json={"code": wrong})
    disable = await mfa.post(
        f"{MFA}/disable", headers=headers, json={"code": enrolled.recovery_codes[0]}
    )
    replace = await mfa.post(
        f"{MFA}/recovery-codes", headers=headers, json={"code": enrolled.recovery_codes[1]}
    )

    assert disable.status_code == 429
    assert replace.status_code == 429
