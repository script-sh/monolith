"""The console handoff (`AUTH_HARDENING.md` D27): a one-time code that opens Console in the
browser that minted it, and in no other."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

import httpx
import pytest
from redis import Redis

from src.app.bootstrap import create_app
from tests.conftest import settings_for
from tests.e2e.conftest import AUTH
from tests.e2e.test_organizations import create_organization
from tests.e2e.test_pull import sign_in

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator

    from fastapi import FastAPI

pytestmark = pytest.mark.integration

HANDOFF = f"{AUTH}/handoff"
EXCHANGE = f"{AUTH}/handoff/exchange"
CONSOLE = "https://console.example.com"
BINDING = "handoff_binding"


@pytest.fixture
def console_app(app: FastAPI, migrated_url: str, redis_endpoint: tuple[str, int]) -> FastAPI:
    host, port = redis_endpoint
    settings = settings_for(migrated_url, redis_host=host, redis_port=port)
    platform = settings.platform.model_copy(
        update={
            "console_base_url": CONSOLE,
            "allowed_origins": (*settings.platform.allowed_origins, CONSOLE),
        }
    )
    return create_app(settings.model_copy(update={"platform": platform}))


@asynccontextmanager
async def browser(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://testserver"
    ) as opened:
        yield opened


@pytest.fixture
async def console(console_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with console_app.router.lifespan_context(console_app), browser(console_app) as opened:
        yield opened


@pytest.fixture
def other_browser(console_app: FastAPI) -> Iterator[httpx.AsyncClient]:
    opened = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=console_app), base_url="https://testserver"
    )
    yield opened


def clears_binding(response: httpx.Response) -> bool:
    cookies = [
        header for header in response.headers.get_list("set-cookie") if header.startswith(BINDING)
    ]
    return len(cookies) == 1 and "Max-Age=0" in cookies[0]


async def mint(client: httpx.AsyncClient, headers: dict[str, str], **body: object) -> str:
    minted = await client.post(HANDOFF, headers=headers, json=body)
    assert minted.status_code == 200, minted.text
    code: str = minted.json()["code"]
    return code


def live_sessions(migrated_url: str, email: str) -> int:
    from sqlalchemy import create_engine, text

    engine = create_engine(migrated_url)
    try:
        with engine.begin() as connection:
            return int(
                connection.execute(
                    text(
                        "SELECT count(*) FROM refresh_tokens "
                        "WHERE user_id = (SELECT id FROM users WHERE email = :u) "
                        "AND revoked_at IS NULL AND expires_at > now()"
                    ),
                    {"u": email},
                ).scalar_one()
            )
    finally:
        engine.dispose()


async def test_a_code_is_minted_only_with_the_refresh_cookie_of_the_caller(
    console: httpx.AsyncClient, console_app: FastAPI
) -> None:
    """A script that lifted the access token has no cookie it can attach."""
    headers = await sign_in(console, email="a@example.com", username="alice")
    async with browser(console_app) as scripted:
        without_cookie = await scripted.post(HANDOFF, headers=headers, json={})
    other = await sign_in(console, email="b@example.com", username="bob")
    async with browser(console_app) as crossed:
        crossed.cookies.set(
            "refresh_token", console.cookies["refresh_token"], domain="testserver.local", path=AUTH
        )
        with_another_users_cookie = await crossed.post(HANDOFF, headers=headers, json={})

    assert without_cookie.status_code == 401
    assert without_cookie.json()["error"]["code"] == "invalid_refresh_token"
    assert BINDING not in without_cookie.headers.get("set-cookie", "")
    assert with_another_users_cookie.status_code == 401
    assert other


async def test_a_code_works_once_and_the_browser_keeps_a_single_session(
    console: httpx.AsyncClient, migrated_url: str
) -> None:
    headers = await sign_in(console, email="a@example.com", username="alice")
    code = await mint(console, headers)
    before = console.cookies["refresh_token"]
    binding = console.cookies[BINDING]

    exchanged = await console.post(EXCHANGE, json={"code": code})

    assert exchanged.status_code == 200, exchanged.text
    assert exchanged.json()["organization_id"] is None
    assert clears_binding(exchanged)
    assert console.cookies["refresh_token"] != before
    assert live_sessions(migrated_url, "a@example.com") == 1

    console.cookies.set(BINDING, binding, domain="testserver.local", path=HANDOFF)
    replayed = await console.post(EXCHANGE, json={"code": code})

    assert replayed.status_code == 401
    assert replayed.json()["error"]["code"] == "invalid_handoff_code"
    assert clears_binding(replayed)


async def test_a_code_without_the_minting_browsers_cookie_opens_nothing(
    console: httpx.AsyncClient, other_browser: httpx.AsyncClient
) -> None:
    """Missing cookie: refused and the code survives, so the real browser still redeems it.
    A different cookie: refused and the code is spent, so a guess is not repeatable."""
    headers = await sign_in(console, email="a@example.com", username="alice")
    code = await mint(console, headers)

    async with other_browser as elsewhere:
        without = await elsewhere.post(EXCHANGE, json={"code": code})
        elsewhere.cookies.set(
            BINDING, "an-attackers-own-value", domain="testserver.local", path=HANDOFF
        )
        with_another = await elsewhere.post(EXCHANGE, json={"code": code})
    after_a_wrong_one = await console.post(EXCHANGE, json={"code": code})

    assert without.status_code == 401
    assert clears_binding(without)
    assert with_another.status_code == 401
    assert clears_binding(with_another)
    assert after_a_wrong_one.status_code == 401
    assert "refresh_token" not in "".join(without.headers.get_list("set-cookie"))


async def test_a_refused_attempt_without_the_cookie_leaves_the_code_for_its_owner(
    console: httpx.AsyncClient, other_browser: httpx.AsyncClient
) -> None:
    headers = await sign_in(console, email="a@example.com", username="alice")
    code = await mint(console, headers)

    async with other_browser as elsewhere:
        assert (await elsewhere.post(EXCHANGE, json={"code": code})).status_code == 401
    redeemed = await console.post(EXCHANGE, json={"code": code})

    assert redeemed.status_code == 200, redeemed.text


async def test_a_code_expires(console: httpx.AsyncClient, redis_endpoint: tuple[str, int]) -> None:
    headers = await sign_in(console, email="a@example.com", username="alice")
    code = await mint(console, headers)
    host, port = redis_endpoint
    cache = Redis(host=host, port=port)
    try:
        keys = list(cache.scan_iter(match="ott:handoff:*"))
        assert len(keys) == 1
        assert 0 < cache.ttl(keys[0]) <= 60
        cache.pexpire(keys[0], 1)
    finally:
        cache.close()
    await asyncio.sleep(0.05)

    expired = await console.post(EXCHANGE, json={"code": code})

    assert expired.status_code == 401
    assert expired.json()["error"]["code"] == "invalid_handoff_code"
    assert clears_binding(expired)


async def test_a_code_dies_with_the_session_it_was_minted_from(
    console: httpx.AsyncClient,
) -> None:
    headers = await sign_in(console, email="a@example.com", username="alice")
    code = await mint(console, headers)
    saved = console.cookies[BINDING]
    await console.post(f"{AUTH}/logout-all", headers=headers)
    console.cookies.set(BINDING, saved, domain="testserver.local", path=HANDOFF)

    exchanged = await console.post(EXCHANGE, json={"code": code})

    assert exchanged.status_code == 401
    assert exchanged.json()["error"]["code"] == "invalid_handoff_code"


async def test_a_browser_signed_in_as_somebody_else_is_not_switched(
    console: httpx.AsyncClient, console_app: FastAPI, migrated_url: str
) -> None:
    """Login CSRF: even holding the binding, the exchange refuses to replace another account's
    session, and touches nothing of it."""
    headers = await sign_in(console, email="a@example.com", username="alice")
    code = await mint(console, headers)
    binding = console.cookies[BINDING]

    async with browser(console_app) as victim:
        await sign_in(victim, email="b@example.com", username="bob")
        victim.cookies.set(BINDING, binding, domain="testserver.local", path=HANDOFF)
        before = victim.cookies["refresh_token"]

        exchanged = await victim.post(EXCHANGE, json={"code": code})

        assert exchanged.status_code == 409
        assert exchanged.json()["error"]["code"] == "handoff_account_mismatch"
        assert clears_binding(exchanged)
        assert victim.cookies["refresh_token"] == before
    assert live_sessions(migrated_url, "b@example.com") == 1
    assert live_sessions(migrated_url, "a@example.com") == 1


async def test_the_organisation_hint_must_name_an_organisation_the_caller_is_in(
    console: httpx.AsyncClient, console_app: FastAPI
) -> None:
    owner = await sign_in(console, email="a@example.com", username="alice")
    organization_id = await create_organization(console, owner)
    async with browser(console_app) as stranger:
        outsider = await sign_in(stranger, email="b@example.com", username="bob")
        refused = await stranger.post(
            HANDOFF, headers=outsider, json={"organization_id": organization_id}
        )

    minted = await console.post(HANDOFF, headers=owner, json={"organization_id": organization_id})
    exchanged = await console.post(EXCHANGE, json={"code": minted.json()["code"]})

    assert refused.status_code == 404
    assert refused.json()["error"]["code"] == "organization_not_found"
    assert minted.json()["url"].startswith(f"{CONSOLE}/handoff#code=")
    assert minted.json()["url"].endswith(f"&org={organization_id}")
    assert exchanged.json()["organization_id"] == organization_id


async def test_the_binding_cookie_is_scoped_and_the_code_is_never_logged(
    console: httpx.AsyncClient,
) -> None:
    records: list[str] = []

    class Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record.getMessage())

    collector = Collect(level=logging.DEBUG)
    logging.getLogger().addHandler(collector)
    try:
        headers = await sign_in(console, email="a@example.com", username="alice")
        minted = await console.post(HANDOFF, headers=headers, json={})
        code = minted.json()["code"]
        binding = console.cookies[BINDING]
        await console.post(EXCHANGE, json={"code": code})
    finally:
        logging.getLogger().removeHandler(collector)

    cookie = next(
        header for header in minted.headers.get_list("set-cookie") if header.startswith(BINDING)
    )
    attributes = cookie.lower()
    for expected in ("httponly", "secure", "samesite=strict", "path=/api/v1/auth/handoff"):
        assert expected in attributes
    assert "max-age=60" in attributes
    assert not any(code in line or binding in line for line in records)


async def test_without_a_console_the_handoff_is_unavailable(client: httpx.AsyncClient) -> None:
    headers = await sign_in(client, email="a@example.com", username="alice")

    minted = await client.post(HANDOFF, headers=headers, json={})

    assert minted.status_code == 503
    assert minted.json()["error"]["code"] == "console_unavailable"
