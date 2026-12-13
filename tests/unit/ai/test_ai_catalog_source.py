from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from src.app.application.common.ports.ai_models import CatalogUnsupportedError, ProviderError
from src.app.domain.ai.catalog import MAX_LISTED_MODELS, EffortStyle, PriceSource
from src.app.domain.ai.providers import ProviderFailure, ProviderKind
from src.app.infrastructure.ai.catalog_source import MAX_LISTING_BYTES, HttpModelCatalogSource
from src.app.infrastructure.ai.clients import Transport

if TYPE_CHECKING:
    from collections.abc import Callable

KEY = "sk-catalog-key"


@dataclass(frozen=True)
class MockedTransport(Transport):
    handler: Callable[[httpx.Request], httpx.Response] | None = None

    def listing_client(self, pinned: bool, timeout_seconds: float) -> httpx.AsyncClient:
        assert self.handler is not None
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


def source(handler: Callable[[httpx.Request], httpx.Response]) -> HttpModelCatalogSource:
    return HttpModelCatalogSource(MockedTransport(allow_private=False, handler=handler))


def answering(payload: Any, status: int = 200) -> Callable[[httpx.Request], httpx.Response]:
    return lambda _: httpx.Response(status, json=payload)


async def test_openrouter_bills_the_dearer_of_completion_and_reasoning_and_needs_both_prices() -> (
    None
):
    payload = {
        "data": [
            {
                "id": "vendor/thinker",
                "context_length": 200000,
                "pricing": {
                    "prompt": "0.000003",
                    "completion": "0.000015",
                    "internal_reasoning": "0.00002",
                },
                "supported_parameters": ["tools", "reasoning"],
                "architecture": {"input_modalities": ["text", "image"]},
            },
            {"id": "vendor/half", "pricing": {"prompt": "0.000001", "completion": "-1"}},
            {"id": "vendor/half"},
            {"id": ""},
            "junk",
        ]
    }

    listing = await source(answering(payload)).list(
        ProviderKind.OPENROUTER, "https://openrouter.ai/api/v1", KEY
    )

    thinker, half = listing.models
    assert listing.complete
    assert (thinker.input_usd_per_mtok, thinker.output_usd_per_mtok) == (
        Decimal("3.0000"),
        Decimal("20.0000"),
    )
    assert thinker.price_source is PriceSource.PROVIDER
    assert (thinker.tool_calling, thinker.effort, thinker.effort_style, thinker.image_input) == (
        True,
        True,
        EffortStyle.REASONING,
        True,
    )
    assert (half.input_usd_per_mtok, half.output_usd_per_mtok, half.price_source) == (
        None,
        None,
        None,
    )
    assert half.tool_calling is None


async def test_openrouter_listing_is_public_and_carries_no_key() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": []})

    await source(handler).list(ProviderKind.OPENROUTER, "https://openrouter.ai/api/v1", KEY)

    assert KEY not in str(seen[0].headers)


async def test_a_body_past_the_size_limit_is_an_incomplete_empty_listing() -> None:
    body = json.dumps({"data": [{"id": "x" * 100}] * (MAX_LISTING_BYTES // 100)})

    listing = await source(lambda _: httpx.Response(200, text=body)).list(
        ProviderKind.OPENAI, "https://api.openai.com/v1", KEY
    )

    assert (listing.models, listing.complete) == ((), False)


async def test_more_models_than_the_cap_keeps_the_cap_and_is_incomplete() -> None:
    payload = {"data": [{"id": f"m{index}"} for index in range(MAX_LISTED_MODELS + 1)]}

    listing = await source(answering(payload)).list(
        ProviderKind.OPENAI, "https://api.openai.com/v1", KEY
    )

    assert (len(listing.models), listing.complete) == (MAX_LISTED_MODELS, False)


async def test_anthropic_pages_until_has_more_ends_and_marks_forced_tools_per_model() -> None:
    pages = {
        None: {
            "data": [
                {
                    "id": "claude-opus-5-5",
                    "max_input_tokens": 1000000,
                    "max_tokens": 128000,
                    "capabilities": {"effort": {"supported": True}},
                }
            ],
            "has_more": True,
            "last_id": "claude-opus-5-5",
        },
        "claude-opus-5-5": {
            "data": [{"id": "claude-opus-5", "capabilities": {"effort": {"supported": True}}}],
            "has_more": False,
            "last_id": "claude-opus-5",
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-api-key"] == KEY
        return httpx.Response(200, json=pages[request.url.params.get("after_id")])

    listing = await source(handler).list(ProviderKind.ANTHROPIC, "https://api.anthropic.com", KEY)

    newest, older = listing.models
    assert listing.complete
    assert (newest.context_window, newest.max_output_tokens) == (1000000, 128000)
    assert (newest.effort_style, newest.forced_tools) == (EffortStyle.EFFORT, False)
    assert older.forced_tools is True


@pytest.mark.parametrize("status", [404, 405])
async def test_a_compatible_server_without_a_model_list_is_unsupported(status: int) -> None:
    with pytest.raises(CatalogUnsupportedError):
        await source(answering({}, status)).list(
            ProviderKind.OPENAI_COMPATIBLE, "https://llm.example.com/v1", KEY
        )


async def test_a_listing_without_data_is_unsupported() -> None:
    with pytest.raises(CatalogUnsupportedError):
        await source(answering({"models": []})).list(
            ProviderKind.OPENAI_COMPATIBLE, "https://llm.example.com/v1", KEY
        )


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (401, ProviderFailure.INVALID_KEY),
        (429, ProviderFailure.RATE_LIMITED),
        (503, ProviderFailure.PROVIDER_DOWN),
    ],
)
async def test_http_failures_map_to_provider_failures(status: int, reason: ProviderFailure) -> None:
    with pytest.raises(ProviderError) as raised:
        await source(answering({}, status)).list(
            ProviderKind.OPENAI, "https://api.openai.com/v1", KEY
        )

    assert raised.value.reason is reason
