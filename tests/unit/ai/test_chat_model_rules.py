from __future__ import annotations

import dataclasses
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import pytest

from src.app.application.ai.errors import ModelNotAllowedError, ModelUnavailableError
from src.app.application.ai.resolve import PlatformModel, ResolveModel
from src.app.application.common.ports.ai_models import AiRouting, AssignedChatModel, AssignedModel
from src.app.domain.ai.catalog import ListedModel, PriceSource
from src.app.domain.ai.chat_models import (
    PLATFORM,
    ChatModel,
    ChatModelListing,
    ModelRef,
    NotSelectable,
    effective,
    platform_entry,
    selectable,
)
from src.app.domain.ai.providers import ProviderKind, ProviderStatus
from src.app.domain.workspaces.value_objects import WorkspaceId

if TYPE_CHECKING:
    from src.app.domain.ai.assignments import Purpose

WORKSPACE = WorkspaceId(uuid.UUID("11111111-1111-1111-1111-111111111111"))
PROVIDER = uuid.UUID("22222222-2222-2222-2222-222222222222")
NOW = datetime(2026, 12, 9, tzinfo=UTC)
PRICED = ListedModel(
    model="m",
    tool_calling=True,
    input_usd_per_mtok=Decimal(3),
    output_usd_per_mtok=Decimal(15),
    price_source=PriceSource.PROVIDER,
)


def entry(**changes: Any) -> ChatModel:
    base = platform_entry(WORKSPACE, NOW, is_default=True)
    return dataclasses.replace(base, ref=ModelRef(PROVIDER, "m"), **changes)


@pytest.mark.parametrize(
    ("catalog", "kind", "complete", "stated", "override", "expected"),
    [
        (None, ProviderKind.OPENAI, False, True, None, NotSelectable.NOT_IN_CATALOG),
        (None, ProviderKind.OPENAI_COMPATIBLE, True, True, None, NotSelectable.NOT_IN_CATALOG),
        (None, ProviderKind.OPENAI_COMPATIBLE, False, None, None, NotSelectable.TOOLS_UNKNOWN),
        (
            None,
            ProviderKind.OPENAI_COMPATIBLE,
            False,
            True,
            (Decimal(1), Decimal(2)),
            None,
        ),
        (None, ProviderKind.OPENAI_COMPATIBLE, False, True, None, NotSelectable.PRICE_UNKNOWN),
        (
            dataclasses.replace(PRICED, tool_calling=False),
            ProviderKind.OPENAI,
            True,
            True,
            None,
            NotSelectable.NO_TOOLS,
        ),
        (
            ListedModel(model="m", tool_calling=True),
            ProviderKind.OPENROUTER,
            True,
            None,
            None,
            None,
        ),
        (PRICED, ProviderKind.ANTHROPIC, True, None, None, None),
    ],
)
def test_what_may_be_added_follows_the_catalogue_and_an_admin_cannot_override_no_tools(
    catalog: ListedModel | None,
    kind: ProviderKind,
    complete: bool,
    stated: bool | None,
    override: tuple[Decimal, Decimal] | None,
    expected: NotSelectable | None,
) -> None:
    reason = selectable(
        catalog,
        missing_since=None,
        catalog_complete=complete,
        kind=kind,
        stated_tools=stated,
        override=override,
    )

    assert reason is expected


def test_a_model_missing_from_a_refresh_is_not_selectable_even_when_priced() -> None:
    reason = selectable(
        PRICED,
        missing_since=NOW,
        catalog_complete=True,
        kind=ProviderKind.OPENAI,
        stated_tools=True,
        override=None,
    )

    assert reason is NotSelectable.MISSING


@pytest.mark.parametrize(
    ("catalog", "complete", "missing"),
    [(None, True, True), (None, False, False), (PRICED, True, False)],
)
def test_an_absent_row_is_missing_only_after_a_complete_refresh(
    catalog: ListedModel | None, complete: bool, missing: bool
) -> None:
    model = effective(entry(), catalog, missing_since=None, catalog_complete=complete)

    assert model.missing is missing


def test_the_override_wins_over_the_listed_price() -> None:
    model = effective(
        entry(input_usd_per_mtok=Decimal(1), output_usd_per_mtok=Decimal(2)),
        PRICED,
        missing_since=None,
        catalog_complete=True,
    )

    assert (model.prices, model.price_source) == ((Decimal(1), Decimal(2)), "override")


@pytest.mark.parametrize(
    "raw",
    [
        {"platform": False},
        {"platform": True, "id": "m"},
        {"id": "m", "provider_id": "not-a-uuid"},
        {"id": "", "provider_id": str(PROVIDER)},
        {"id": "m"},
        "m",
    ],
)
def test_a_malformed_model_reference_is_no_reference(raw: object) -> None:
    assert ModelRef.from_body(raw) is None


def test_a_model_reference_round_trips_through_a_body() -> None:
    ref = ModelRef(PROVIDER, "vendor/m")

    assert ModelRef.from_body(ref.to_body()) == ref
    assert ModelRef.from_body(PLATFORM.to_body()) == PLATFORM


class OneEntry(AiRouting):
    def __init__(self, found: AssignedChatModel | None) -> None:
        self.found = found

    async def assignment(self, workspace_id: WorkspaceId, purpose: Purpose) -> None:
        return None

    async def chat_model(
        self, workspace_id: WorkspaceId, ref: ModelRef | None
    ) -> AssignedChatModel | None:
        return self.found


def chosen(catalog: ListedModel | None, *, complete: bool, status: ProviderStatus) -> ResolveModel:
    listing = ChatModelListing(
        entry=entry(),
        provider_name="P",
        provider_kind=ProviderKind.OPENAI,
        provider_usable=True,
        catalog=catalog,
        missing_since=None,
        catalog_complete=complete,
    )
    provider = AssignedModel(
        provider_id=PROVIDER,
        provider_name="P",
        kind=ProviderKind.OPENAI,
        status=status,
        disabled=False,
        model="m",
        max_output_tokens=4096,
    )
    return ResolveModel(
        OneEntry(AssignedChatModel(listing, provider, has_budget=False)),
        platform=PlatformModel(None, "fake"),
        fallback=True,
        providers_enabled=True,
        agent_fallback=True,
    )


async def test_a_default_that_went_missing_is_refused_not_replaced_by_the_platform() -> None:
    resolve = chosen(None, complete=True, status=ProviderStatus.OK)

    with pytest.raises(ModelUnavailableError) as refused:
        await resolve.resolve_chat(WORKSPACE, None, platform_allowed=True)

    assert refused.value.reason == "missing"
    assert await resolve.usable_chat(WORKSPACE, None, platform_allowed=True) is None


async def test_an_entry_whose_provider_did_not_join_is_refused_not_routed_to_the_platform() -> None:
    listing = ChatModelListing(
        entry=entry(),
        provider_name=None,
        provider_kind=None,
        provider_usable=False,
        catalog=None,
        missing_since=None,
        catalog_complete=False,
    )
    resolve = ResolveModel(
        OneEntry(AssignedChatModel(listing, None, has_budget=False)),
        platform=PlatformModel(None, "fake"),
        fallback=True,
        providers_enabled=True,
        agent_fallback=True,
    )

    with pytest.raises(ModelUnavailableError) as refused:
        await resolve.resolve_chat(WORKSPACE, None, platform_allowed=True)

    assert refused.value.reason == "provider"
    assert await resolve.usable_chat(WORKSPACE, None, platform_allowed=True) is None


async def test_a_model_off_the_list_is_not_allowed_while_no_default_is_just_unassigned() -> None:
    resolve = ResolveModel(
        OneEntry(None),
        platform=PlatformModel(None, "fake"),
        fallback=True,
        providers_enabled=True,
        agent_fallback=True,
    )

    with pytest.raises(ModelNotAllowedError):
        await resolve.resolve_chat(WORKSPACE, ModelRef(PROVIDER, "m"), platform_allowed=True)
    assert await resolve.resolve_chat(WORKSPACE, None, platform_allowed=True) is None
