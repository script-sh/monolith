from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from typing import TYPE_CHECKING, Final

from src.app.domain.ai.catalog import PriceSource
from src.app.domain.ai.providers import ProviderKind

if TYPE_CHECKING:
    from collections.abc import Mapping

    from src.app.domain.ai.catalog import ListedModel

PRICE_TABLE_VERSION: Final = "2026-12-09"

_ANTHROPIC: Final = {
    "claude-fable-5-2": ("8", "40"),
    "claude-fable-5-1": ("10", "50"),
    "claude-fable-5": ("10", "50"),
    "claude-opus-5-5": ("4", "20"),
    "claude-opus-5": ("5", "25"),
    "claude-opus-4-8": ("5", "25"),
    "claude-opus-4-7": ("5", "25"),
    "claude-opus-4-6": ("5", "25"),
    "claude-opus-4-5-20251101": ("5", "25"),
    "claude-sonnet-5-5": ("2", "10"),
    "claude-sonnet-5": ("2", "10"),
    "claude-sonnet-4-6": ("3", "15"),
    "claude-haiku-5-5": ("0.50", "2.50"),
    "claude-haiku-4-5-20251001": ("1", "5"),
}

_OPENAI: Final = {
    "gpt-5": ("1.25", "10"),
    "gpt-5-mini": ("0.25", "2"),
    "gpt-5-nano": ("0.05", "0.40"),
    "gpt-4.1": ("2", "8"),
    "gpt-4.1-mini": ("0.40", "1.60"),
    "gpt-4.1-nano": ("0.10", "0.40"),
    "gpt-4o": ("2.50", "10"),
    "gpt-4o-mini": ("0.15", "0.60"),
}

PRICES: Final[Mapping[tuple[ProviderKind, str], tuple[Decimal, Decimal]]] = {
    **{
        (ProviderKind.ANTHROPIC, model): (Decimal(i), Decimal(o))
        for model, (i, o) in _ANTHROPIC.items()
    },
    **{(ProviderKind.OPENAI, model): (Decimal(i), Decimal(o)) for model, (i, o) in _OPENAI.items()},
}

PRICED_KINDS: Final = frozenset({ProviderKind.ANTHROPIC, ProviderKind.OPENAI})


def with_table_price(kind: ProviderKind, listed: ListedModel) -> ListedModel:
    if kind not in PRICED_KINDS or listed.priced:
        return listed
    found = PRICES.get((kind, listed.model))
    if found is None:
        return listed
    return replace(
        listed,
        input_usd_per_mtok=found[0],
        output_usd_per_mtok=found[1],
        price_source=PriceSource.TABLE,
        price_table_version=PRICE_TABLE_VERSION,
    )
