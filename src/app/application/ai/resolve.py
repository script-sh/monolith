from __future__ import annotations

import uuid
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final

from src.app.application.ai.errors import (
    AiProviderDisabledError,
    InsufficientFundsError,
    InvalidKeyError,
    ModelNotAllowedError,
    ModelUnavailableError,
)
from src.app.application.ai.providers import AiProvidersDisabledError
from src.app.application.common.ports.ai_models import Route, RouteSource, UnreachableAssignment
from src.app.core.errors.base import PaymentRequiredError
from src.app.domain.ai.assignments import DEFAULT_OUTPUT_TOKENS, Purpose
from src.app.domain.ai.catalog import EffortStyle
from src.app.domain.ai.chat_models import Unusable, unusable
from src.app.domain.ai.providers import ProviderKind, ProviderStatus

if TYPE_CHECKING:
    from decimal import Decimal

    from src.app.application.common.ports.ai_models import (
        AiRouting,
        AssignedChatModel,
        AssignedModel,
    )
    from src.app.domain.ai.chat_models import Effort, ModelRef
    from src.app.domain.workspaces.value_objects import WorkspaceId

REFUSALS: Final = (
    AiProvidersDisabledError,
    AiProviderDisabledError,
    InvalidKeyError,
    PaymentRequiredError,
    ModelNotAllowedError,
    ModelUnavailableError,
)
PERSON_CAPPED: Final = frozenset({Purpose.AGENT, Purpose.TRANSCRIBE})
FAKE_IDENTITY: Final = "fake"
FAKE_MODEL: Final = "fake"


@dataclass(frozen=True, slots=True)
class PlatformModel:
    kind: ProviderKind | None
    model: str
    input_usd_per_mtok: Decimal | None = None
    output_usd_per_mtok: Decimal | None = None
    effort: bool = False


@dataclass(frozen=True, slots=True)
class PlatformTranscription:
    kind: ProviderKind | None
    model: str
    usd_per_minute: Decimal | None


def workspace_identity(kind: ProviderKind, model: str, provider_id: uuid.UUID) -> str:
    return f"{kind.value}:{model}@{provider_id}"


def public_identity(identity: str | None) -> str | None:
    if identity is None:
        return None
    head, separator, tail = identity.rpartition("@")
    if not separator:
        return identity
    try:
        uuid.UUID(tail)
    except ValueError:
        return identity
    return head


class ResolveModel:
    def __init__(
        self,
        routing: AiRouting,
        *,
        platform: PlatformModel | None,
        fallback: bool,
        providers_enabled: bool,
        agent_fallback: bool = False,
        transcribe_platform: PlatformTranscription | None = None,
    ) -> None:
        self._transcribe_platform = transcribe_platform
        self._agent_fallback = agent_fallback
        self._routing = routing
        self._platform = platform
        self._fallback = fallback
        self._providers_enabled = providers_enabled

    async def resolve(
        self, workspace_id: WorkspaceId, purpose: Purpose, *, platform_allowed: bool
    ) -> Route | None:
        if purpose is Purpose.AGENT:
            return await self.resolve_chat(workspace_id, None, platform_allowed=platform_allowed)
        assigned = await self._routing.assignment(workspace_id, purpose)
        if isinstance(assigned, UnreachableAssignment):
            raise AiProviderDisabledError
        if assigned is not None:
            return self._workspace_route(workspace_id, purpose, assigned)
        if not platform_allowed:
            return None
        if purpose is Purpose.TRANSCRIBE:
            return self._transcription_route(workspace_id)
        if not self._fallback:
            return None
        return self._platform_route(workspace_id, purpose)

    async def resolve_chat(
        self,
        workspace_id: WorkspaceId,
        ref: ModelRef | None,
        effort: Effort | None = None,
        *,
        platform_allowed: bool,
    ) -> Route | None:
        found = await self._routing.chat_model(workspace_id, ref)
        if found is None:
            if ref is not None:
                raise ModelNotAllowedError
            return None
        if found.provider is None:
            if not found.listing.entry.ref.platform:
                raise ModelUnavailableError(Unusable.PROVIDER.value)
            if not (platform_allowed and self._agent_fallback):
                return None
            route = self._platform_route(workspace_id, Purpose.AGENT)
            if route is None or effort is None or not self.supports_effort(found):
                return route
            return replace(route, effort=effort, effort_style=EffortStyle.REASONING)
        route = self._workspace_route(workspace_id, Purpose.AGENT, found.provider)
        model = found.listing.effective()
        reason = unusable(model)
        if reason is not None:
            raise ModelUnavailableError(reason.value)
        chosen = effort if model.supports_effort else None
        return replace(
            route,
            effort=chosen,
            effort_style=None if chosen is None else model.effort_style,
            forced_tools=model.forced_tools,
        )

    @property
    def platform_effort(self) -> bool:
        return self._platform is not None and self._platform.effort

    def supports_effort(self, found: AssignedChatModel) -> bool:
        if found.provider is None:
            return self.platform_effort
        return found.listing.effective().supports_effort

    async def usable_chat(
        self,
        workspace_id: WorkspaceId,
        ref: ModelRef | None,
        effort: Effort | None = None,
        *,
        platform_allowed: bool,
    ) -> Route | None:
        try:
            return await self.resolve_chat(
                workspace_id, ref, effort, platform_allowed=platform_allowed
            )
        except REFUSALS:
            return None

    async def usable(
        self, workspace_id: WorkspaceId, purpose: Purpose, *, platform_allowed: bool
    ) -> Route | None:
        try:
            return await self.resolve(workspace_id, purpose, platform_allowed=platform_allowed)
        except REFUSALS:
            return None

    def _workspace_route(
        self, workspace_id: WorkspaceId, purpose: Purpose, assigned: AssignedModel
    ) -> Route:
        if assigned.disabled:
            raise AiProviderDisabledError
        if not self._providers_enabled:
            raise AiProvidersDisabledError
        if assigned.status is ProviderStatus.UNFUNDED:
            raise InsufficientFundsError
        if assigned.status is ProviderStatus.INVALID:
            raise InvalidKeyError
        return Route(
            source=RouteSource.WORKSPACE,
            workspace_id=workspace_id,
            purpose=purpose,
            kind=assigned.kind,
            model=assigned.model,
            max_output_tokens=assigned.max_output_tokens,
            identity=workspace_identity(assigned.kind, assigned.model, assigned.provider_id),
            provider_id=assigned.provider_id,
            input_usd_per_mtok=assigned.input_usd_per_mtok,
            output_usd_per_mtok=assigned.output_usd_per_mtok,
            usd_per_minute=assigned.usd_per_minute,
            person_daily_usd=assigned.person_daily_usd
            if purpose in PERSON_CAPPED and assigned.person_daily_usd
            else None,
            forced_tools=assigned.forced_tools,
        )

    def _transcription_route(self, workspace_id: WorkspaceId) -> Route | None:
        platform = self._transcribe_platform
        if platform is None:
            return None
        offline = platform.kind is None
        if not offline and platform.usd_per_minute is None:
            return None
        return Route(
            source=RouteSource.PLATFORM,
            workspace_id=workspace_id,
            purpose=Purpose.TRANSCRIBE,
            kind=platform.kind,
            model=FAKE_MODEL if offline else platform.model,
            max_output_tokens=DEFAULT_OUTPUT_TOKENS,
            identity=FAKE_IDENTITY if offline else f"openai:{platform.model}",
            usd_per_minute=None if offline else platform.usd_per_minute,
        )

    def _platform_route(self, workspace_id: WorkspaceId, purpose: Purpose) -> Route | None:
        platform = self._platform
        if platform is None:
            return None
        offline = platform.kind is None
        agent = purpose is Purpose.AGENT
        if (
            agent
            and not offline
            and (platform.input_usd_per_mtok is None or platform.output_usd_per_mtok is None)
        ):
            return None
        return Route(
            source=RouteSource.PLATFORM,
            workspace_id=workspace_id,
            purpose=purpose,
            kind=platform.kind,
            model=FAKE_MODEL if offline else platform.model,
            max_output_tokens=DEFAULT_OUTPUT_TOKENS,
            identity=FAKE_IDENTITY if offline else f"openai:{platform.model}",
            input_usd_per_mtok=platform.input_usd_per_mtok if agent else None,
            output_usd_per_mtok=platform.output_usd_per_mtok if agent else None,
        )
