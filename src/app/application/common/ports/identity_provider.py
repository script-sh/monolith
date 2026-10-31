from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.app.domain.users.identities.identity import Provider, ProviderProfile


class IdentityProviderRejectedError(Exception):
    """The provider refused the code: wrong, expired, already used, or for another client."""


class IdentityProviderUnavailableError(Exception):
    """The provider could not be asked, or answered something that is not a profile."""


class IdentityProvider(ABC):
    """One OAuth provider (`OAUTH_SPEC.md` O2). Its tokens never leave the adapter."""

    provider: Provider

    @abstractmethod
    async def authorize_url(self, *, state: str, code_challenge: str, redirect_uri: str) -> str: ...

    @abstractmethod
    async def profile(
        self, *, code: str, code_verifier: str, redirect_uri: str
    ) -> ProviderProfile: ...


class IdentityProviders:
    """The providers this deployment has an app at (O1)."""

    def __init__(self, providers: list[IdentityProvider]) -> None:
        self._by_name = {provider.provider: provider for provider in providers}

    def enabled(self) -> list[Provider]:
        return sorted(self._by_name)

    def get(self, provider: Provider) -> IdentityProvider | None:
        return self._by_name.get(provider)
