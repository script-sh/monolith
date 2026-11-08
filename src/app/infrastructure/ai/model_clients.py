from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from src.app.application.ai.providers import open_key
from src.app.application.common.ports.ai_models import ProviderError
from src.app.domain.ai.providers import FIXED_BASE_URLS, ProviderFailure, ProviderKind
from src.app.infrastructure.ai.clients import DEFAULT_TEMPERATURE, ModelSpec, chat_model

if TYPE_CHECKING:
    import uuid
    from collections.abc import AsyncIterator, Awaitable, Callable

    from langchain_core.language_models import BaseChatModel

    from src.app.application.common.ports.ai_models import Caller, Route
    from src.app.application.common.ports.secret_box import SecretBox
    from src.app.domain.ai.providers import Provider
    from src.app.domain.workspaces.value_objects import WorkspaceId
    from src.app.infrastructure.ai.clients import Transport

logger = logging.getLogger(__name__)

type ProviderLookup = Callable[[WorkspaceId, uuid.UUID], Awaitable[Provider | None]]


@dataclass(frozen=True, slots=True)
class PlatformEndpoint:
    endpoint: str | None
    key: str = field(repr=False)


class ModelClients:
    def __init__(
        self,
        lookup: ProviderLookup,
        box: SecretBox,
        transport: Transport,
        platform: PlatformEndpoint | None,
        *,
        timeout_seconds: float,
    ) -> None:
        self._lookup = lookup
        self._box = box
        self._transport = transport
        self._platform = platform
        self._timeout_seconds = timeout_seconds

    @asynccontextmanager
    async def for_(
        self, route: Route, caller: Caller, *, temperature: float | None = DEFAULT_TEMPERATURE
    ) -> AsyncIterator[BaseChatModel]:
        spec = await self._spec(route, temperature)
        async with chat_model(spec, self._transport) as model:
            yield model

    async def _spec(self, route: Route, temperature: float | None) -> ModelSpec:
        if route.provider_id is None:
            return self._platform_spec(route, temperature)
        provider = await self._lookup(route.workspace_id, route.provider_id)
        if provider is None:
            logger.warning("ai_provider_gone", extra={"provider_id": str(route.provider_id)})
            raise ProviderError(ProviderFailure.PROVIDER_DOWN)
        return ModelSpec(
            kind=provider.kind,
            endpoint=provider.endpoint,
            key=open_key(self._box, provider),
            model=route.model,
            max_output_tokens=route.max_output_tokens,
            timeout_seconds=self._timeout_seconds,
            pinned=provider.kind is not ProviderKind.ANTHROPIC,
            temperature=temperature,
        )

    def _platform_spec(self, route: Route, temperature: float | None) -> ModelSpec:
        platform = self._platform
        if platform is None:
            raise ProviderError(ProviderFailure.PROVIDER_DOWN)
        return ModelSpec(
            kind=ProviderKind.OPENAI,
            endpoint=platform.endpoint or FIXED_BASE_URLS[ProviderKind.OPENAI],
            key=platform.key,
            model=route.model,
            max_output_tokens=route.max_output_tokens,
            timeout_seconds=self._timeout_seconds,
            pinned=False,
            temperature=temperature,
        )
