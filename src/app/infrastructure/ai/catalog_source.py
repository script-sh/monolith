from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Final

import httpx

from src.app.application.common.ports.ai_models import (
    CatalogUnsupportedError,
    ModelCatalogSource,
    ProviderError,
)
from src.app.domain.ai.catalog import (
    MAX_CATALOG_MODEL,
    MAX_LISTED_MODELS,
    EffortStyle,
    ListedModel,
    Listing,
    PriceSource,
    per_mtok,
)
from src.app.domain.ai.providers import ProviderFailure, ProviderKind
from src.app.infrastructure.ai.usage import count_of

if TYPE_CHECKING:
    from src.app.infrastructure.ai.clients import Transport

LISTING_TIMEOUT_SECONDS: Final = 20.0
ANTHROPIC_VERSION: Final = "2026-10-21"
MAX_LISTING_BYTES: Final = 8 * 1024 * 1024
ANTHROPIC_PAGE: Final = 1000
ANTHROPIC_MAX_PAGES: Final = 5
FORCED_TOOLS_ACCEPTED: Final = (
    "claude-opus-4",
    "claude-sonnet-4",
    "claude-haiku-",
)
FORCED_TOOLS_ACCEPTED_EXACT: Final = frozenset(
    {"claude-opus-5", "claude-sonnet-5", "claude-fable-5", "claude-mythos-5"}
)


OPENROUTER_ANTHROPIC: Final = "anthropic/"


class ListingTooLargeError(Exception):
    pass


def _accepts_forced_tools(model: str) -> bool:
    return model in FORCED_TOOLS_ACCEPTED_EXACT or model.startswith(FORCED_TOOLS_ACCEPTED)


def _object(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _text(value: object, limit: int = MAX_CATALOG_MODEL) -> str | None:
    return value[:limit] if isinstance(value, str) and value else None


def _supported(tree: object, *path: str) -> bool | None:
    node = tree
    for step in path:
        if not isinstance(node, dict):
            return None
        node = node.get(step)
    if not isinstance(node, dict):
        return None
    flag = node.get("supported")
    return flag if isinstance(flag, bool) else None


def _openrouter_model(raw: dict[str, Any]) -> ListedModel | None:
    model = raw.get("id")
    if not isinstance(model, str) or not 1 <= len(model) <= MAX_CATALOG_MODEL:
        return None
    pricing = _object(raw.get("pricing"))
    prompt = per_mtok(pricing.get("prompt"))
    completion = per_mtok(pricing.get("completion"))
    reasoning = per_mtok(pricing.get("internal_reasoning"))
    output = completion
    if completion is not None and reasoning is not None:
        output = max(completion, reasoning)
    priced = prompt is not None and output is not None
    parameters = raw.get("supported_parameters")
    supported = (
        {item for item in parameters if isinstance(item, str)}
        if isinstance(parameters, list)
        else None
    )
    top = _object(raw.get("top_provider"))
    modalities = _object(raw.get("architecture")).get("input_modalities")
    reasons = None if supported is None else "reasoning" in supported
    claude = model.startswith(OPENROUTER_ANTHROPIC)
    return ListedModel(
        model=model,
        name=_text(raw.get("name")),
        context_window=count_of(raw.get("context_length")),
        max_output_tokens=count_of(top.get("max_completion_tokens")),
        input_usd_per_mtok=prompt if priced else None,
        output_usd_per_mtok=output if priced else None,
        price_source=PriceSource.PROVIDER if priced else None,
        tool_calling=None if supported is None else "tools" in supported,
        effort=None if reasons and claude else reasons,
        effort_style=EffortStyle.REASONING if reasons else None,
        forced_tools=_accepts_forced_tools(
            model.removeprefix(OPENROUTER_ANTHROPIC).replace(".", "-")
        )
        if claude
        else None,
        image_input="image" in modalities if isinstance(modalities, list) else None,
    )


def _anthropic_model(raw: dict[str, Any]) -> ListedModel | None:
    model = raw.get("id")
    if not isinstance(model, str) or not 1 <= len(model) <= MAX_CATALOG_MODEL:
        return None
    capabilities = raw.get("capabilities")
    effort = _supported(capabilities, "effort")
    return ListedModel(
        model=model,
        name=_text(raw.get("display_name")),
        context_window=count_of(raw.get("max_input_tokens")),
        max_output_tokens=count_of(raw.get("max_tokens")),
        tool_calling=True,
        effort=bool(effort),
        effort_style=EffortStyle.EFFORT if effort else None,
        forced_tools=_accepts_forced_tools(model),
        image_input=_supported(capabilities, "image_input"),
    )


def _bare_model(raw: dict[str, Any]) -> ListedModel | None:
    model = raw.get("id")
    if not isinstance(model, str) or not 1 <= len(model) <= MAX_CATALOG_MODEL:
        return None
    return ListedModel(model=model)


async def _json(
    client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str],
    params: dict[str, str | int] | None = None,
) -> Any:
    async with client.stream("GET", url, headers=headers, params=params) as response:
        if response.status_code in (401, 403):
            raise ProviderError(ProviderFailure.INVALID_KEY)
        if response.status_code == 429:
            raise ProviderError(ProviderFailure.RATE_LIMITED)
        if response.status_code in (404, 405):
            raise CatalogUnsupportedError
        if response.status_code != 200:
            raise ProviderError(ProviderFailure.PROVIDER_DOWN)
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body.extend(chunk)
            if len(body) > MAX_LISTING_BYTES:
                raise ListingTooLargeError
    try:
        return json.loads(body)
    except ValueError as invalid:
        raise CatalogUnsupportedError from invalid


def _items(payload: Any) -> list[dict[str, Any]]:
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        raise CatalogUnsupportedError
    return [item for item in data if isinstance(item, dict)]


def _bounded(models: list[ListedModel], complete: bool) -> Listing:
    unique: dict[str, ListedModel] = {}
    for listed in models:
        unique.setdefault(listed.model, listed)
    kept = list(unique.values())
    if len(kept) > MAX_LISTED_MODELS:
        return Listing(tuple(kept[:MAX_LISTED_MODELS]), complete=False)
    return Listing(tuple(kept), complete=complete)


class HttpModelCatalogSource(ModelCatalogSource):
    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    async def list(self, kind: ProviderKind, endpoint: str, key: str) -> Listing:
        pinned = kind is not ProviderKind.ANTHROPIC
        try:
            async with self._transport.listing_client(pinned, LISTING_TIMEOUT_SECONDS) as client:
                if kind is ProviderKind.ANTHROPIC:
                    return await self._anthropic(client, endpoint, key)
                if kind is ProviderKind.OPENROUTER:
                    items = _items(await _json(client, f"{endpoint}/models", {}))
                    return _bounded([m for m in map(_openrouter_model, items) if m], True)
                headers = {"Authorization": f"Bearer {key}"}
                items = _items(await _json(client, f"{endpoint}/models", headers))
                return _bounded([m for m in map(_bare_model, items) if m], True)
        except ListingTooLargeError:
            return Listing((), complete=False)
        except httpx.HTTPError as failure:
            raise ProviderError(ProviderFailure.PROVIDER_DOWN) from failure

    async def _anthropic(self, client: httpx.AsyncClient, endpoint: str, key: str) -> Listing:
        headers = {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION}
        models: list[ListedModel] = []
        after: str | None = None
        for _ in range(ANTHROPIC_MAX_PAGES):
            params: dict[str, str | int] = {"limit": ANTHROPIC_PAGE}
            if after is not None:
                params["after_id"] = after
            payload = await _json(client, f"{endpoint}/v1/models", headers, params)
            models.extend(m for m in map(_anthropic_model, _items(payload)) if m)
            last = payload.get("last_id")
            if not payload.get("has_more") or not isinstance(last, str):
                return _bounded(models, True)
            after = last
        return _bounded(models, False)
