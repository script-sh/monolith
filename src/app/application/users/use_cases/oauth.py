"""Signing in with, and connecting, a GitHub or Google account (`OAUTH_SPEC.md`)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from src.app.application.common.ports.identity_provider import (
    IdentityProviderRejectedError,
    IdentityProviderUnavailableError,
)
from src.app.application.common.ports.oauth_flows import (
    OAuthFlow,
    OAuthFlowUnavailableError,
    OAuthIntent,
)
from src.app.core.errors.base import ServiceUnavailableError
from src.app.domain.users.entities.user import User
from src.app.domain.users.errors.user_errors import (
    EmailNotVerifiedError,
    IdentityNotFoundError,
    IdentityTakenError,
    InvalidCredentialsError,
    OAuthAccountDeactivatedError,
    OAuthAccountExistsError,
    OAuthCodeInvalidError,
    OAuthEmailUnverifiedError,
    OAuthProviderNotFoundError,
    OAuthStateInvalidError,
    OAuthUnavailableError,
    ProviderAlreadyLinkedError,
)
from src.app.domain.users.identities.identity import LinkedIdentity, Provider
from src.app.domain.users.value_objects.email import Email
from src.app.domain.workspaces.entities import Membership, Workspace
from src.app.domain.workspaces.value_objects import Role

if TYPE_CHECKING:
    from src.app.application.common.ports.identity_provider import (
        IdentityProvider,
        IdentityProviders,
    )
    from src.app.application.common.ports.oauth_flows import OAuthFlows
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.users.dto.session_dto import MfaChallengeDTO, SessionDTO
    from src.app.application.users.services.account_mailer import AccountMailer
    from src.app.application.users.services.auth_throttle import AuthThrottle
    from src.app.application.users.services.handle_generator import HandleGenerator
    from src.app.application.users.services.reauthentication import Reauthentication
    from src.app.application.users.services.second_factor import SecondFactor
    from src.app.domain.users.identities.identity import IdentityRepository, ProviderProfile
    from src.app.domain.users.repositories.user_repository import UserRepository
    from src.app.domain.users.value_objects.user_id import UserId
    from src.app.domain.workspaces.repositories import WorkspaceRepository

FLOW_TTL_SECONDS: Final = 600
_VERIFIER_BYTES: Final = 64
_UNAVAILABLE: Final = "Sign-in with a provider is temporarily unavailable."


def code_challenge(verifier: str) -> str:
    """RFC 7636 S256."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


@dataclass(frozen=True, slots=True)
class StartedSignIn:
    authorize_url: str
    state: str


class OAuthGate:
    """What every start and finish shares: the provider, the throttle, the redirect URI, and the
    single-use, browser-bound state (O3, O4, O12)."""

    def __init__(
        self,
        providers: IdentityProviders,
        flows: OAuthFlows,
        throttle: AuthThrottle,
        public_base_url: str,
    ) -> None:
        self._providers = providers
        self._flows = flows
        self._throttle = throttle
        self._public_base_url = public_base_url

    def enabled(self) -> list[Provider]:
        return self._providers.enabled()

    def _provider(self, name: str) -> IdentityProvider:
        try:
            parsed = Provider(name)
        except ValueError as exc:
            raise OAuthProviderNotFoundError from exc
        provider = self._providers.get(parsed)
        if provider is None:
            raise OAuthProviderNotFoundError
        return provider

    def _redirect_uri(self, provider: Provider) -> str:
        return f"{self._public_base_url}/oauth/{provider.value}"

    async def start(
        self,
        name: str,
        intent: OAuthIntent,
        *,
        user_id: UserId | None,
        client_ip: str | None,
    ) -> StartedSignIn:
        provider = self._provider(name)
        await self._throttle.check_oauth(client_ip=client_ip)
        verifier = secrets.token_urlsafe(_VERIFIER_BYTES)
        try:
            state = await self._flows.begin(
                OAuthFlow(
                    provider=provider.provider,
                    intent=intent,
                    code_verifier=verifier,
                    user_id=None if user_id is None else user_id.value,
                ),
                FLOW_TTL_SECONDS,
            )
        except OAuthFlowUnavailableError as exc:
            raise ServiceUnavailableError(_UNAVAILABLE) from exc
        url = await provider.authorize_url(
            state=state,
            code_challenge=code_challenge(verifier),
            redirect_uri=self._redirect_uri(provider.provider),
        )
        return StartedSignIn(authorize_url=url, state=state)

    async def finish(
        self,
        name: str,
        intent: OAuthIntent,
        *,
        code: str,
        state: str,
        browser_state: str | None,
        client_ip: str | None,
    ) -> tuple[OAuthFlow, ProviderProfile]:
        provider = self._provider(name)
        await self._throttle.check_oauth(client_ip=client_ip)
        # The cookie set by `start` in this browser: a state carried in by a link from somebody
        # else's sign-in does not have it (O4).
        if not browser_state or not hmac.compare_digest(browser_state, state):
            raise OAuthStateInvalidError
        try:
            flow = await self._flows.take(state)
        except OAuthFlowUnavailableError as exc:
            raise ServiceUnavailableError(_UNAVAILABLE) from exc
        if flow is None or flow.provider != provider.provider or flow.intent != intent:
            raise OAuthStateInvalidError
        try:
            profile = await provider.profile(
                code=code,
                code_verifier=flow.code_verifier,
                redirect_uri=self._redirect_uri(provider.provider),
            )
        except IdentityProviderRejectedError as exc:
            raise OAuthCodeInvalidError from exc
        except IdentityProviderUnavailableError as exc:
            raise OAuthUnavailableError from exc
        return flow, profile


class SignInWithProvider:
    def __init__(
        self,
        gate: OAuthGate,
        users: UserRepository,
        identities: IdentityRepository,
        handles: HandleGenerator,
        workspaces: WorkspaceRepository,
        second_factor: SecondFactor,
        mailer: AccountMailer,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._gate = gate
        self._users = users
        self._identities = identities
        self._handles = handles
        self._workspaces = workspaces
        self._second_factor = second_factor
        self._mailer = mailer
        self._unit_of_work = unit_of_work

    async def execute(
        self,
        provider: str,
        *,
        code: str,
        state: str,
        browser_state: str | None,
        client_ip: str | None = None,
        user_agent: str | None = None,
    ) -> SessionDTO | MfaChallengeDTO:
        _, profile = await self._gate.finish(
            provider,
            OAuthIntent.SIGN_IN,
            code=code,
            state=state,
            browser_state=browser_state,
            client_ip=client_ip,
        )
        user = await self._account_for(Provider(provider), profile)
        session = await self._second_factor.sign_in(
            user, user_agent=user_agent, client_ip=client_ip
        )
        await self._unit_of_work.commit()
        return session

    async def _account_for(self, provider: Provider, profile: ProviderProfile) -> User:
        owner = await self._identities.owner(provider, profile.subject)
        if owner is not None:
            user = await self._users.get_by_id(owner)
            if user is None:
                await self._refuse_deactivated(await self._users.find_deactivated_by_id(owner))
                raise InvalidCredentialsError
            return user

        if not profile.email or not profile.email_verified:
            raise OAuthEmailUnverifiedError
        email = Email(profile.email)
        user = await self._users.get_by_email(email)
        if user is None:
            await self._refuse_deactivated(await self._users.find_deactivated_by_email(email))
            user = await self._open_account(email, profile)
        elif not user.is_email_verified:
            # O7: whoever registered this address never proved it, and may not be its owner.
            raise OAuthAccountExistsError
        assert user.id is not None
        await self._identities.add(
            LinkedIdentity(
                user_id=user.id,
                provider=provider,
                subject=profile.subject,
                login=profile.login,
                created_at=datetime.now(UTC),
            )
        )
        return user

    async def _refuse_deactivated(self, deactivated: User | None) -> None:
        """O8: the provider proved who this is, so the answer may say so; the mailbox is still
        what brings the account back."""
        if deactivated is None:
            return
        await self._mailer.send_reactivation(deactivated)
        raise OAuthAccountDeactivatedError

    async def _open_account(self, email: Email, profile: ProviderProfile) -> User:
        user = await self._users.add(
            User.from_provider(email=email, username=await self._handles.generate(profile.login))
        )
        assert user.id is not None
        personal = Workspace.personal(user.id, user.created_at)
        await self._workspaces.add(
            personal, Membership(personal.id, user.id, Role.OWNER, personal.created_at)
        )
        return user


class StartProviderLink:
    """O10, O13: only a verified account, and only on proof that it is the owner at the keyboard
    (D22). The proof is asked here and not at the finish, which comes back from the provider's
    site with nothing of the user's but the state bound to this browser."""

    def __init__(
        self,
        gate: OAuthGate,
        reauthentication: Reauthentication,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._gate = gate
        self._reauthentication = reauthentication
        self._unit_of_work = unit_of_work

    async def execute(
        self,
        user_id: UserId,
        provider: str,
        *,
        password: str | None,
        code: str | None,
        client_ip: str | None,
    ) -> StartedSignIn:
        user = await self._reauthentication.require(
            user_id, password=password, code=code, client_ip=client_ip
        )
        if not user.is_email_verified:
            raise EmailNotVerifiedError
        started = await self._gate.start(
            provider, OAuthIntent.LINK, user_id=user_id, client_ip=client_ip
        )
        await self._unit_of_work.commit()
        return started


class LinkProvider:
    """O10: connect a provider account to the signed-in one."""

    def __init__(
        self,
        gate: OAuthGate,
        users: UserRepository,
        identities: IdentityRepository,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._gate = gate
        self._users = users
        self._identities = identities
        self._unit_of_work = unit_of_work

    async def execute(
        self,
        user_id: UserId,
        provider: str,
        *,
        code: str,
        state: str,
        browser_state: str | None,
        client_ip: str | None = None,
    ) -> LinkedIdentity:
        flow, profile = await self._gate.finish(
            provider,
            OAuthIntent.LINK,
            code=code,
            state=state,
            browser_state=browser_state,
            client_ip=client_ip,
        )
        if flow.user_id != user_id.value:
            raise OAuthStateInvalidError
        user = await self._users.get_by_id(user_id)
        if user is None or not user.is_email_verified:
            raise EmailNotVerifiedError
        linked = await self._identities.for_user(user_id)
        same = next(
            (i for i in linked if i.provider == flow.provider and i.subject == profile.subject),
            None,
        )
        if same is not None:
            return same
        if await self._identities.owner(flow.provider, profile.subject) is not None:
            raise IdentityTakenError
        if any(identity.provider == flow.provider for identity in linked):
            raise ProviderAlreadyLinkedError
        identity = LinkedIdentity(
            user_id=user_id,
            provider=flow.provider,
            subject=profile.subject,
            login=profile.login,
            created_at=datetime.now(UTC),
        )
        await self._identities.add(identity)
        await self._unit_of_work.commit()
        return identity


class ListIdentities:
    def __init__(self, identities: IdentityRepository) -> None:
        self._identities = identities

    async def execute(self, user_id: UserId) -> list[LinkedIdentity]:
        return await self._identities.for_user(user_id)


class UnlinkIdentity:
    """O11: allowed even for the last one; an emailed code still opens a verified address. On
    proof of ownership (D22): removing a sign-in method is how an owner evicts a foothold, and
    how a thief of an access token would take the owner's own way in."""

    def __init__(
        self,
        identities: IdentityRepository,
        reauthentication: Reauthentication,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._identities = identities
        self._reauthentication = reauthentication
        self._unit_of_work = unit_of_work

    async def execute(
        self,
        user_id: UserId,
        provider: str,
        *,
        password: str | None = None,
        code: str | None = None,
        client_ip: str | None = None,
    ) -> None:
        await self._reauthentication.require(
            user_id, password=password, code=code, client_ip=client_ip
        )
        try:
            parsed = Provider(provider)
        except ValueError as exc:
            raise IdentityNotFoundError from exc
        if not await self._identities.remove(user_id, parsed):
            raise IdentityNotFoundError
        await self._unit_of_work.commit()
