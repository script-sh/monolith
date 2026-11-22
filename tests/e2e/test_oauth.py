"""Signing in with a provider (`OAUTH_SPEC.md`). GitHub is replaced at the HTTP level, so the
adapter, the state cookie and the account rules are what is under test."""

from __future__ import annotations

import asyncio
import base64
import hashlib
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx

from src.app.bootstrap import create_app
from src.app.core.config.settings import MfaSettings, OAuthSettings
from tests.conftest import settings_for
from tests.e2e.conftest import AUTH, EMAIL, ME, PASSWORD
from tests.e2e.test_access_tokens import sql
from tests.e2e.test_mfa import enrol
from tests.e2e.test_pull import sign_in

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator

    from fastapi import FastAPI

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

GITHUB = f"{AUTH}/oauth/github"
REDIRECT_URI = "http://localhost:8000/oauth/github"


class GitHub:
    """One person at GitHub, and every token request the platform made."""

    def __init__(self, router: respx.MockRouter) -> None:
        self.id = 583231
        self.login = "Octo.Cat"
        self.email = EMAIL
        self.verified = True
        self.token_requests: list[dict[str, list[str]]] = []
        router.post("https://github.com/login/oauth/access_token").mock(side_effect=self._token)
        router.get("https://api.github.com/user").mock(
            side_effect=lambda _: httpx.Response(200, json={"id": self.id, "login": self.login})
        )
        router.get("https://api.github.com/user/emails").mock(
            side_effect=lambda _: httpx.Response(
                200,
                json=[
                    {"email": "old@example.com", "primary": False, "verified": True},
                    {"email": self.email, "primary": True, "verified": self.verified},
                ],
            )
        )

    def _token(self, request: httpx.Request) -> httpx.Response:
        form = parse_qs(request.content.decode())
        self.token_requests.append(form)
        if form["code"] == ["refused"]:
            return httpx.Response(200, json={"error": "bad_verification_code"})
        return httpx.Response(200, json={"access_token": "gho_test", "token_type": "bearer"})


@pytest.fixture
def github() -> Iterator[GitHub]:
    with respx.mock(assert_all_called=False) as router:
        yield GitHub(router)


@pytest.fixture
def oauth_app(app: FastAPI, migrated_url: str, redis_endpoint: tuple[str, int]) -> FastAPI:
    """Depends on `app` for its truncation and flush."""
    host, port = redis_endpoint
    settings = settings_for(migrated_url, redis_host=host, redis_port=port)
    return create_app(
        settings.model_copy(
            update={
                "oauth": OAuthSettings(
                    _env_file=None, GITHUB_CLIENT_ID="client-id", GITHUB_CLIENT_SECRET="secret"
                ),
                "mfa": MfaSettings(_env_file=None, MFA_KEY="22" * 32),
            }
        )
    )


def browser(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://testserver")


@pytest.fixture
async def oauth(oauth_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with oauth_app.router.lifespan_context(oauth_app), browser(oauth_app) as opened:
        yield opened


async def start(client: httpx.AsyncClient, path: str = GITHUB, **kwargs: Any) -> str:
    started = await client.post(f"{path}/start", **kwargs)
    assert started.status_code == 200, started.text
    return str(started.json()["authorize_url"])


def state_of(authorize_url: str) -> str:
    return parse_qs(urlparse(authorize_url).query)["state"][0]


async def finish(
    client: httpx.AsyncClient,
    state: str,
    code: str = "code",
    path: str = f"{GITHUB}/callback",
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    return await client.post(path, headers=headers, json={"code": code, "state": state})


async def via_github(client: httpx.AsyncClient) -> httpx.Response:
    return await finish(client, state_of(await start(client)))


def bearer(response: httpx.Response) -> dict[str, str]:
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def test_a_first_sign_in_opens_an_account_and_the_next_one_returns_to_it(
    oauth: httpx.AsyncClient, github: GitHub, migrated_url: str
) -> None:
    authorize_url = await start(oauth)
    first = await finish(oauth, state_of(authorize_url))
    me = (await oauth.get(ME, headers=bearer(first))).json()
    again = await via_github(oauth)
    workspaces = await oauth.get("/api/v1/workspaces", headers=bearer(first))

    query = parse_qs(urlparse(authorize_url).query)
    (token_request,) = github.token_requests[:1]
    verifier = token_request["code_verifier"][0]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    assert query["code_challenge"] == [challenge.decode()]
    assert query["code_challenge_method"] == ["S256"]
    assert query["redirect_uri"] == token_request["redirect_uri"] == [REDIRECT_URI]
    assert "refresh_token=" in first.headers["set-cookie"]
    assert me["email"] == EMAIL
    assert me["email_verified_at"] is not None
    assert (me["username"], me["username_claimed"], me["has_password"]) == (
        "octo-cat",
        False,
        False,
    )
    assert (await oauth.get(ME, headers=bearer(again))).json()["id"] == me["id"]
    assert [w["kind"] for w in workspaces.json()["items"]] == ["personal"]
    assert await sql(migrated_url, "SELECT count(*) FROM user_identities") == [(1,)]


async def test_only_an_account_that_proved_the_address_is_linked(
    oauth: httpx.AsyncClient, github: GitHub, migrated_url: str
) -> None:
    """O7: a password account registered with somebody's address must not receive their sign-in."""
    headers = await sign_in(oauth)

    refused = await via_github(oauth)
    linked_before = await sql(migrated_url, "SELECT count(*) FROM user_identities")
    await sql(migrated_url, "UPDATE users SET email_verified_at = now()")
    accepted = await via_github(oauth)

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "oauth_account_exists"
    assert linked_before == [(0,)]
    me = (await oauth.get(ME, headers=headers)).json()
    assert (await oauth.get(ME, headers=bearer(accepted))).json()["id"] == me["id"]


async def test_a_provider_address_that_is_not_verified_opens_nothing(
    oauth: httpx.AsyncClient, github: GitHub, migrated_url: str
) -> None:
    github.verified = False

    refused = await via_github(oauth)

    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "oauth_email_unverified"
    assert await sql(
        migrated_url, "SELECT count(*) FROM users WHERE email = 'user@example.com'"
    ) == [(0,)]


async def test_the_state_belongs_to_the_browser_that_started_and_works_once(
    oauth: httpx.AsyncClient, oauth_app: FastAPI, github: GitHub
) -> None:
    """O4: a stranger's link carries a state without its cookie; a replayed callback is spent."""
    earlier = state_of(await start(oauth))
    later = state_of(await start(oauth))

    async with browser(oauth_app) as stranger:
        without_cookie = await finish(stranger, later)
    for_another_state = await finish(oauth, earlier)
    accepted = await finish(oauth, later)
    oauth.cookies.set("oauth_state", later, domain="testserver", path="/api/v1/auth")
    replayed = await finish(oauth, later)

    assert without_cookie.json()["error"]["code"] == "oauth_state_invalid"
    assert for_another_state.json()["error"]["code"] == "oauth_state_invalid"
    assert accepted.status_code == 200, accepted.text
    assert replayed.status_code == 401
    assert replayed.json()["error"]["code"] == "oauth_state_invalid"


async def test_a_code_the_provider_refuses_is_a_401(
    oauth: httpx.AsyncClient, github: GitHub
) -> None:
    refused = await finish(oauth, state_of(await start(oauth)), code="refused")

    assert refused.status_code == 401
    assert refused.json()["error"]["code"] == "oauth_code_invalid"


async def test_an_account_with_a_second_factor_still_asks_for_it(
    oauth: httpx.AsyncClient, github: GitHub, mailbox: Mailbox
) -> None:
    headers = bearer(await via_github(oauth))
    await oauth.post(f"{AUTH}/otp/request", json={"email": EMAIL})
    await enrol(oauth, headers, {"code": mailbox.last_code()})

    challenged = await via_github(oauth)

    assert challenged.status_code == 202
    assert "mfa_token" in challenged.json()
    assert "refresh_token=" not in challenged.headers.get("set-cookie", "")


async def verified_sign_in(
    client: httpx.AsyncClient, mailbox: Mailbox, **overrides: object
) -> dict[str, str]:
    headers = await sign_in(client, **overrides)
    confirmed = await client.post(
        f"{AUTH}/verify-email/confirm", json={"token": mailbox.last_token()}
    )
    assert confirmed.status_code == 204, confirmed.text
    return headers


PROOF = {"password": PASSWORD}


async def test_linking_connects_this_account_and_never_one_somebody_else_holds(
    oauth: httpx.AsyncClient, github: GitHub, mailbox: Mailbox
) -> None:
    owner = await verified_sign_in(oauth, mailbox, email="owner@example.com", username="owner")
    other = await verified_sign_in(oauth, mailbox, email="other@example.com", username="other")
    link = f"{GITHUB}/link"

    link_state = state_of(await start(oauth, link, headers=owner, json=PROOF))
    wrong_intent = await finish(oauth, link_state)
    linked = await finish(
        oauth,
        state_of(await start(oauth, link, headers=owner, json=PROOF)),
        path=link,
        headers=owner,
    )
    listed = await oauth.get(f"{ME}/identities", headers=owner)
    taken = await finish(
        oauth,
        state_of(await start(oauth, link, headers=other, json=PROOF)),
        path=link,
        headers=other,
    )
    signed_in = await via_github(oauth)
    removed = await oauth.request("DELETE", f"{ME}/identities/github", headers=owner, json=PROOF)

    assert wrong_intent.json()["error"]["code"] == "oauth_state_invalid"
    assert linked.status_code == 201, linked.text
    assert [(i["provider"], i["login"]) for i in listed.json()["items"]] == [("github", "Octo.Cat")]
    assert taken.status_code == 409
    assert taken.json()["error"]["code"] == "oauth_identity_taken"
    owner_id = (await oauth.get(ME, headers=owner)).json()["id"]
    assert (await oauth.get(ME, headers=bearer(signed_in))).json()["id"] == owner_id
    assert removed.status_code == 204
    assert (await oauth.get(f"{ME}/identities", headers=owner)).json()["items"] == []


async def test_a_generated_handle_is_claimed_once_and_a_password_can_be_set_by_mail(
    oauth: httpx.AsyncClient, github: GitHub, mailbox: Mailbox
) -> None:
    """D21 and O11: the two things an account opened through a provider does not have yet."""
    headers = bearer(await via_github(oauth))

    claimed = await oauth.post(f"{ME}/username", headers=headers, json={"username": "octavia"})
    again = await oauth.post(f"{ME}/username", headers=headers, json={"username": "octavius"})
    await oauth.post(f"{AUTH}/password/forgot", json={"email": EMAIL})
    reset = await oauth.post(
        f"{AUTH}/password/reset",
        json={"token": mailbox.last_token(), "new_password": PASSWORD},
    )
    password_login = await oauth.post(f"{AUTH}/login", json={"email": EMAIL, "password": PASSWORD})

    assert (claimed.json()["username"], claimed.json()["username_claimed"]) == ("octavia", True)
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "username_already_claimed"
    assert reset.status_code == 204, reset.text
    assert password_login.status_code == 200


async def test_only_the_configured_providers_are_offered(
    oauth: httpx.AsyncClient, client: httpx.AsyncClient
) -> None:
    configured = await oauth.get(f"{AUTH}/oauth/providers")
    unset = await client.get(f"{AUTH}/oauth/providers")
    google = await oauth.post(f"{AUTH}/oauth/google/start")

    assert configured.json() == {"providers": ["github"]}
    assert unset.json() == {"providers": []}
    assert google.status_code == 404


async def test_an_unverified_account_cannot_connect_a_provider(
    oauth: httpx.AsyncClient, github: GitHub
) -> None:
    """W1: whoever registered an address never proved it, and a provider linked now would
    outlive the real owner's verification and reset."""
    headers = await sign_in(oauth)

    refused = await oauth.post(f"{GITHUB}/link/start", headers=headers, json=PROOF)

    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "email_unverified"


async def test_connecting_a_provider_needs_the_password_and_a_wrong_one_is_refused(
    oauth: httpx.AsyncClient, github: GitHub, mailbox: Mailbox
) -> None:
    """W2: a stolen access token alone must not be enough to add a way back in."""
    headers = await verified_sign_in(oauth, mailbox)

    without = await oauth.post(f"{GITHUB}/link/start", headers=headers)
    wrong = await oauth.post(
        f"{GITHUB}/link/start", headers=headers, json={"password": "not-the-password"}
    )
    unlinked = await oauth.delete(f"{ME}/identities/github", headers=headers)

    assert without.status_code == 403
    assert without.json()["error"]["code"] == "reauthentication_required"
    assert (wrong.status_code, wrong.json()["error"]["code"]) == (401, "invalid_credentials")
    assert unlinked.status_code == 403


async def test_the_first_proof_of_an_address_removes_what_was_set_up_before_it(
    oauth: httpx.AsyncClient, github: GitHub, mailbox: Mailbox, migrated_url: str
) -> None:
    """W1: the attacker registered the victim's address, and holds a password, a linked
    GitHub account and a personal access token. The victim signs in by the emailed code."""
    attacker = await sign_in(oauth)
    made = await oauth.post(
        "/api/v1/users/me/tokens", headers=attacker, json={"name": "ci", **PROOF}
    )
    assert made.status_code == 201, made.text
    await sql(
        migrated_url,
        "INSERT INTO user_identities (user_id, provider, provider_user_id, login, created_at) "
        "SELECT id, 'github', '583231', 'attacker', now() FROM users "
        "WHERE email = 'user@example.com'",
    )

    await asyncio.sleep(1.1)

    await oauth.post(f"{AUTH}/otp/request", json={"email": EMAIL})
    by_code = await oauth.post(
        f"{AUTH}/otp/verify", json={"email": EMAIL, "code": mailbox.last_code()}
    )
    github_sign_in = await via_github(oauth)
    attackers_password = await oauth.post(
        f"{AUTH}/login", json={"email": EMAIL, "password": PASSWORD}
    )
    refreshed = await oauth.post(f"{AUTH}/refresh")

    assert by_code.status_code == 200, by_code.text
    assert await sql(
        migrated_url, "SELECT count(*) FROM user_identities WHERE login = 'attacker'"
    ) == [(0,)]
    assert await sql(migrated_url, "SELECT count(*) FROM api_tokens WHERE revoked_at IS NULL") == [
        (0,)
    ]
    assert attackers_password.status_code == 401
    assert (await oauth.get(ME, headers=attacker)).status_code == 401
    assert github_sign_in.status_code == 200
    assert refreshed.status_code == 200
