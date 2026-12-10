from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

import httpx
from langchain_anthropic import ChatAnthropic
from langchain_openai import ChatOpenAI

from src.app.domain.ai.providers import ProviderKind
from src.app.infrastructure.ai.pinned_transport import PinnedTransport

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

    from langchain_core.callbacks import BaseCallbackHandler
    from langchain_core.language_models import BaseChatModel

    from src.app.infrastructure.ai.addresses import Resolver

DEFAULT_TEMPERATURE: Final = 0.2


@dataclass(frozen=True, slots=True)
class ModelSpec:
    kind: ProviderKind
    endpoint: str
    key: str = field(repr=False)
    model: str
    max_output_tokens: int
    timeout_seconds: float
    pinned: bool
    max_retries: int = 1
    temperature: float | None = DEFAULT_TEMPERATURE
    effort: str | None = None


@dataclass(frozen=True, slots=True)
class Transport:
    allow_private: bool
    resolver: Resolver | None = None
    is_public: Callable[[str], bool] | None = None

    def client(self, spec: ModelSpec) -> httpx.AsyncClient:
        return self.listing_client(spec.pinned, spec.timeout_seconds)

    def listing_client(self, pinned: bool, timeout_seconds: float) -> httpx.AsyncClient:
        if not pinned:
            return httpx.AsyncClient(
                trust_env=False, follow_redirects=False, timeout=timeout_seconds
            )
        options: dict[str, Any] = {"allow_private": self.allow_private}
        if self.resolver is not None:
            options["resolver"] = self.resolver
        if self.is_public is not None:
            options["is_public"] = self.is_public
        return httpx.AsyncClient(
            transport=PinnedTransport(**options),
            trust_env=False,
            follow_redirects=False,
            timeout=timeout_seconds,
        )


@asynccontextmanager
async def chat_model(
    spec: ModelSpec,
    transport: Transport,
    *,
    extra_body: dict[str, Any] | None = None,
    callbacks: list[BaseCallbackHandler] | None = None,
) -> AsyncIterator[BaseChatModel]:
    if spec.kind is ProviderKind.ANTHROPIC:
        options: dict[str, Any] = {
            "model": spec.model,
            "api_key": spec.key,
            "base_url": spec.endpoint,
            "max_tokens": spec.max_output_tokens,
            "timeout": spec.timeout_seconds,
            "max_retries": spec.max_retries,
        }
        if spec.effort is not None:
            options["output_config"] = {"effort": spec.effort}
        elif spec.temperature is not None:
            options["temperature"] = spec.temperature
        if callbacks is not None:
            options["callbacks"] = callbacks
        yield ChatAnthropic(**options)
        return
    async with transport.client(spec) as client:
        openai_options: dict[str, Any] = {
            "model": spec.model,
            "api_key": spec.key,
            "base_url": spec.endpoint,
            "max_completion_tokens": spec.max_output_tokens,
            "timeout": spec.timeout_seconds,
            "max_retries": spec.max_retries,
            "http_async_client": client,
            "openai_proxy": None,
        }
        if spec.effort is not None:
            openai_options["reasoning_effort"] = spec.effort
        elif spec.temperature is not None and not _reasons(extra_body):
            openai_options["temperature"] = spec.temperature
        if extra_body is not None:
            openai_options["extra_body"] = extra_body
        if callbacks is not None:
            openai_options["callbacks"] = callbacks
        yield ChatOpenAI(**openai_options)


def _reasons(extra_body: dict[str, Any] | None) -> bool:
    return extra_body is not None and "reasoning" in extra_body
