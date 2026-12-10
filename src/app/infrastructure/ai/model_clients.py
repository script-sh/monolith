from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from src.app.application.ai.providers import open_key
from src.app.application.common.ports.ai_models import ProviderError
from src.app.domain.ai.assignments import Purpose
from src.app.domain.ai.providers import FIXED_BASE_URLS, ProviderFailure, ProviderKind
from src.app.infrastructure.ai.clients import DEFAULT_TEMPERATURE, ModelSpec, chat_model
from src.app.infrastructure.ai.ledger import LedgerCallback

if TYPE_CHECKING:
    import uuid
    from collections.abc import AsyncIterator, Awaitable, Callable
    from decimal import Decimal

    import httpx
    from langchain_core.language_models import BaseChatModel

    from src.app.application.common.ports.ai_allowance import AiAllowance
    from src.app.application.common.ports.ai_ledger import AiLedger
    from src.app.application.common.ports.ai_models import Caller, Route
    from src.app.application.common.ports.secret_box import SecretBox
    from src.app.domain.ai.providers import Provider
    from src.app.domain.workspaces.value_objects import WorkspaceId
    from src.app.infrastructure.ai.balance import OpenRouterBalance
    from src.app.infrastructure.ai.clients import Transport
    from src.app.infrastructure.ai.ledger import Balance

logger = logging.getLogger(__name__)

COST_INCLUDED: Final = {"usage": {"include": True}}

type ProviderLookup = Callable[[WorkspaceId, uuid.UUID], Awaitable[Provider | None]]


@dataclass(frozen=True, slots=True)
class PlatformEndpoint:
    endpoint: str | None
    key: str = field(repr=False)


def extra_body(route: Route) -> dict[str, Any] | None:
    if route.kind is not ProviderKind.OPENROUTER:
        return None
    if route.effort is None:
        return COST_INCLUDED
    return {**COST_INCLUDED, "reasoning": {"effort": route.effort.value}}


def spec_effort(route: Route) -> str | None:
    if route.effort is None or route.kind is ProviderKind.OPENROUTER:
        return None
    return route.effort.value


class ModelClients:
    def __init__(
        self,
        lookup: ProviderLookup,
        box: SecretBox,
        transport: Transport,
        platform: PlatformEndpoint | None,
        ledger: AiLedger,
        balance: OpenRouterBalance,
        *,
        timeout_seconds: float,
        allowance: AiAllowance | None = None,
    ) -> None:
        self._allowance = allowance
        self._lookup = lookup
        self._ledger = ledger
        self._balance = balance
        self._box = box
        self._transport = transport
        self._platform = platform
        self._timeout_seconds = timeout_seconds

    @asynccontextmanager
    async def for_(
        self, route: Route, caller: Caller, *, temperature: float | None = DEFAULT_TEMPERATURE
    ) -> AsyncIterator[BaseChatModel]:
        spec = await self.spec_for(route, temperature)
        callback = LedgerCallback(
            self._ledger, route, caller, self._balance_check(route, spec), self._allowance
        )
        async with chat_model(
            spec, self._transport, extra_body=extra_body(route), callbacks=[callback]
        ) as model:
            yield model

    def http_client(self, spec: ModelSpec) -> httpx.AsyncClient:
        return self._transport.client(spec)

    def _balance_check(self, route: Route, spec: ModelSpec) -> Balance | None:
        provider_id = route.provider_id
        if provider_id is None or route.kind is not ProviderKind.OPENROUTER:
            return None

        async def remaining() -> Decimal | None:
            return await self._balance.remaining(provider_id, spec)

        return remaining

    async def spec_for(
        self, route: Route, temperature: float | None = DEFAULT_TEMPERATURE
    ) -> ModelSpec:
        if route.provider_id is None:
            if (
                route.purpose is Purpose.TRANSCRIBE
                and not route.offline
                and route.kind is not ProviderKind.OPENROUTER
            ):
                raise ProviderError(ProviderFailure.PROVIDER_DOWN)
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
            effort=spec_effort(route),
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
            effort=spec_effort(route),
        )
