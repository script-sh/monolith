from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest

from src.app.application.ai.errors import (
    AiProviderDisabledError,
    InsufficientFundsError,
    InvalidKeyError,
)
from src.app.application.ai.providers import AiProvidersDisabledError
from src.app.application.ai.resolve import PlatformModel, public_identity
from src.app.application.common.ports.ai_models import RouteSource
from src.app.domain.ai.assignments import Purpose
from src.app.domain.ai.providers import ProviderKind, ProviderStatus
from tests.ai_doubles import PROVIDER_ID, WORKSPACE, assigned, resolver

if TYPE_CHECKING:
    from src.app.application.common.ports.ai_models import AssignedModel

OPENAI = PlatformModel(ProviderKind.OPENAI, "gpt-4o-mini")


@pytest.mark.parametrize(
    ("found", "error"),
    [
        (assigned(disabled=True), AiProviderDisabledError),
        (assigned(status=ProviderStatus.UNFUNDED), InsufficientFundsError),
        (assigned(status=ProviderStatus.INVALID), InvalidKeyError),
        (assigned(disabled=True, status=ProviderStatus.UNFUNDED), AiProviderDisabledError),
    ],
)
async def test_a_chosen_provider_that_cannot_serve_refuses_and_never_falls_back(
    found: AssignedModel, error: type[Exception]
) -> None:
    with pytest.raises(error):
        await resolver(found, platform=OPENAI).resolve(
            WORKSPACE, Purpose.GENERATE, platform_allowed=True
        )


async def test_a_chosen_provider_without_a_sealing_key_refuses_with_providers_disabled() -> None:
    with pytest.raises(AiProvidersDisabledError):
        await resolver(assigned(), platform=OPENAI, providers_enabled=False).resolve(
            WORKSPACE, Purpose.EXPLAIN, platform_allowed=True
        )


@pytest.mark.parametrize("status", [ProviderStatus.OK, ProviderStatus.DOWN])
async def test_an_ok_or_down_provider_is_the_route_and_its_identity_names_model_and_account(
    status: ProviderStatus,
) -> None:
    route = await resolver(assigned(status=status), platform=OPENAI).resolve(
        WORKSPACE, Purpose.ANALYZE, platform_allowed=False
    )

    assert route is not None
    assert route.source is RouteSource.WORKSPACE
    assert route.identity == f"openrouter:vendor/model@{PROVIDER_ID}"
    assert (route.workspace_id, route.purpose, route.max_output_tokens) == (
        WORKSPACE,
        Purpose.ANALYZE,
        2048,
    )


async def test_without_an_assignment_the_platform_serves_only_when_it_may() -> None:
    allowed = await resolver(platform=OPENAI).resolve(
        WORKSPACE, Purpose.GENERATE, platform_allowed=True
    )
    operator = await resolver(platform=OPENAI).resolve(
        WORKSPACE, Purpose.GENERATE, platform_allowed=False
    )

    assert allowed is not None
    assert (allowed.source, allowed.identity, allowed.provider_id) == (
        RouteSource.PLATFORM,
        "openai:gpt-4o-mini",
        None,
    )
    assert operator is None


@pytest.mark.parametrize(
    ("platform", "fallback", "purpose"),
    [
        (OPENAI, False, Purpose.GENERATE),
        (OPENAI, True, Purpose.AGENT),
        (None, True, Purpose.GENERATE),
    ],
)
async def test_no_fallback_for_the_switch_the_agent_or_a_disabled_platform(
    platform: PlatformModel | None, fallback: bool, purpose: Purpose
) -> None:
    route = await resolver(platform=platform, fallback=fallback).resolve(
        WORKSPACE, purpose, platform_allowed=True
    )

    assert route is None


async def test_the_offline_platform_keeps_its_cache_identity() -> None:
    route = await resolver(platform=PlatformModel(None, "gpt-4o-mini")).resolve(
        WORKSPACE, Purpose.EXPLAIN, platform_allowed=True
    )

    assert route is not None
    assert (route.offline, route.identity) == (True, "fake")


async def test_a_read_never_raises_and_answers_none_for_a_refused_route() -> None:
    refused = await resolver(assigned(status=ProviderStatus.UNFUNDED), platform=OPENAI).usable(
        WORKSPACE, Purpose.GENERATE, platform_allowed=True
    )
    disabled = await resolver(assigned(disabled=True)).usable(
        WORKSPACE, Purpose.GENERATE, platform_allowed=True
    )

    assert (refused, disabled) == (None, None)


def test_the_public_identity_drops_only_the_account_suffix() -> None:
    account = uuid.UUID("11111111-2222-3333-4444-555555555555")

    assert public_identity(f"openrouter:vendor/model@{account}") == "openrouter:vendor/model"
    assert public_identity(f"openai_compatible:model@2025@{account}") == (
        "openai_compatible:model@2025"
    )
    assert public_identity("openai:model@2025") == "openai:model@2025"
    assert public_identity("offline-rules-v1") == "offline-rules-v1"
    assert public_identity(None) is None
