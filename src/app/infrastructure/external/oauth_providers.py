"""GitHub and Google through `httpx-oauth` (`OAUTH_SPEC.md` O2, O5). The access token lives in
a local variable for the two profile reads and is never stored or logged."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

import httpx
from httpx_oauth.clients.github import GitHubOAuth2
from httpx_oauth.clients.google import GoogleOAuth2
from httpx_oauth.oauth2 import GetAccessTokenError

from src.app.application.common.ports.identity_provider import (
    IdentityProvider,
    IdentityProviderRejectedError,
    IdentityProviderUnavailableError,
)
from src.app.domain.users.identities.identity import Provider, ProviderProfile

if TYPE_CHECKING:
    from httpx_oauth.oauth2 import BaseOAuth2

TIMEOUT_SECONDS: Final = 10.0
GITHUB_API: Final = "https://api.github.com"
GOOGLE_USERINFO: Final = "https://openidconnect.googleapis.com/v1/userinfo"
_CLIENT_ERROR: Final = range(400, 500)


async def _access_token(
    client: BaseOAuth2[Any], code: str, code_verifier: str, redirect_uri: str
) -> str:
    """GitHub answers a bad code with `200 {"error": ...}`, Google with a 400: both are the
    provider refusing, not the provider being down."""
    try:
        token = await client.get_access_token(code, redirect_uri, code_verifier)
    except GetAccessTokenError as exc:
        if exc.response is not None and exc.response.status_code in _CLIENT_ERROR:
            raise IdentityProviderRejectedError(str(exc)) from exc
        raise IdentityProviderUnavailableError(str(exc)) from exc
    access_token = token.get("access_token")
    if not isinstance(access_token, str) or not access_token:
        raise IdentityProviderRejectedError(str(token.get("error", "no access token")))
    return access_token


async def _get_json(url: str, access_token: str, headers: dict[str, str] | None = None) -> Any:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as http:
            response = await http.get(
                url, headers={"Authorization": f"Bearer {access_token}", **(headers or {})}
            )
            response.raise_for_status()
            return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise IdentityProviderUnavailableError(f"{url}: {type(exc).__name__}") from exc


class GitHubIdentityProvider(IdentityProvider):
    provider = Provider.GITHUB
    _HEADERS: Final = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }

    def __init__(self, client_id: str, client_secret: str) -> None:
        self._client = GitHubOAuth2(client_id, client_secret, scopes=["read:user", "user:email"])

    async def authorize_url(self, *, state: str, code_challenge: str, redirect_uri: str) -> str:
        return await self._client.get_authorization_url(
            redirect_uri,
            state=state,
            code_challenge=code_challenge,
            code_challenge_method="S256",
        )

    async def profile(self, *, code: str, code_verifier: str, redirect_uri: str) -> ProviderProfile:
        access_token = await _access_token(self._client, code, code_verifier, redirect_uri)
        user = await _get_json(f"{GITHUB_API}/user", access_token, self._HEADERS)
        emails = await _get_json(f"{GITHUB_API}/user/emails", access_token, self._HEADERS)
        if not isinstance(user, dict) or "id" not in user or not isinstance(emails, list):
            raise IdentityProviderUnavailableError("GitHub answered something unexpected")
        primary = next(
            (
                entry
                for entry in emails
                if isinstance(entry, dict) and entry.get("primary") and entry.get("email")
            ),
            None,
        )
        return ProviderProfile(
            subject=str(user["id"]),
            email=None if primary is None else str(primary["email"]),
            email_verified=primary is not None and primary.get("verified") is True,
            login=str(user["login"]) if user.get("login") else None,
        )


class GoogleIdentityProvider(IdentityProvider):
    provider = Provider.GOOGLE

    def __init__(self, client_id: str, client_secret: str) -> None:
        self._client = GoogleOAuth2(client_id, client_secret, scopes=["openid", "email"])

    async def authorize_url(self, *, state: str, code_challenge: str, redirect_uri: str) -> str:
        return await self._client.get_authorization_url(
            redirect_uri,
            state=state,
            code_challenge=code_challenge,
            code_challenge_method="S256",
            extras_params={"prompt": "select_account"},
        )

    async def profile(self, *, code: str, code_verifier: str, redirect_uri: str) -> ProviderProfile:
        access_token = await _access_token(self._client, code, code_verifier, redirect_uri)
        claims = await _get_json(GOOGLE_USERINFO, access_token)
        if not isinstance(claims, dict) or not claims.get("sub"):
            raise IdentityProviderUnavailableError("Google answered something unexpected")
        email = claims.get("email")
        return ProviderProfile(
            subject=str(claims["sub"]),
            email=str(email) if email else None,
            email_verified=claims.get("email_verified") is True,
            login=str(email).split("@", 1)[0] if email else None,
        )
