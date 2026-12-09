from __future__ import annotations

from decimal import Decimal

import pytest

from src.app.domain.ai.catalog import ListedModel, PriceSource, per_mtok
from src.app.domain.ai.price_table import PRICE_TABLE_VERSION, with_table_price
from src.app.domain.ai.providers import ProviderKind


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0.000003", Decimal("3.0000")),
        ("0.00000015", Decimal("0.1500")),
        ("0.0000000000001", Decimal("0.0001")),
        ("0", Decimal("0.0000")),
        (" 0.000003 ", Decimal("3.0000")),
        ("-1", None),
        ("", None),
        ("abc", None),
        ("NaN", None),
        ("Infinity", None),
        ("1", None),
        (True, None),
        (None, None),
    ],
)
def test_a_listed_price_becomes_dollars_per_million_rounded_up_or_unknown(
    raw: object, expected: Decimal | None
) -> None:
    assert per_mtok(raw) == expected


def test_the_table_never_replaces_a_price_the_provider_listed() -> None:
    listed = ListedModel(
        model="claude-opus-5-5",
        input_usd_per_mtok=Decimal("1"),
        output_usd_per_mtok=Decimal("2"),
        price_source=PriceSource.PROVIDER,
    )

    assert with_table_price(ProviderKind.ANTHROPIC, listed) is listed


def test_the_table_prices_only_its_own_kind_and_stamps_its_version() -> None:
    bare = ListedModel(model="claude-opus-5-5")

    priced = with_table_price(ProviderKind.ANTHROPIC, bare)
    compatible = with_table_price(ProviderKind.OPENAI_COMPATIBLE, bare)

    assert (priced.input_usd_per_mtok, priced.output_usd_per_mtok) == (Decimal(4), Decimal(20))
    assert (priced.price_source, priced.price_table_version) == (
        PriceSource.TABLE,
        PRICE_TABLE_VERSION,
    )
    assert compatible is bare
