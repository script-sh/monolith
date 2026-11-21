from __future__ import annotations

import wave
from decimal import Decimal
from io import BytesIO
from typing import TYPE_CHECKING

import pytest

from src.app.application.ai.errors import AiProviderDisabledError
from src.app.application.ai.resolve import PlatformModel, PlatformTranscription, ResolveModel
from src.app.application.common.ports.ai_models import RouteSource
from src.app.core.config.settings import AiSettings, AssistantSettings, GenerationSettings
from src.app.core.di.ai_providers import platform_transcription
from src.app.domain.ai.assignments import Purpose
from src.app.domain.ai.budget import has_cost_source
from src.app.domain.ai.providers import ProviderKind
from src.app.infrastructure.ai.transcription_probe import silent_wav
from tests.ai_doubles import WORKSPACE as WORKSPACE_ID
from tests.ai_doubles import StubRouting, assigned

if TYPE_CHECKING:
    from src.app.application.common.ports.ai_models import AssignedModel

FAKE_DICTATION = PlatformTranscription(None, "fake", None)
GENERATION = PlatformModel(ProviderKind.OPENAI, "gpt-4o-mini")


def resolving(
    found: AssignedModel | None = None,
    *,
    transcribe: PlatformTranscription | None = FAKE_DICTATION,
    fallback: bool = True,
    agent_fallback: bool = True,
) -> ResolveModel:
    return ResolveModel(
        StubRouting(found),
        platform=GENERATION,
        fallback=fallback,
        providers_enabled=True,
        agent_fallback=agent_fallback,
        transcribe_platform=transcribe,
    )


async def test_a_disabled_dictation_provider_refuses_and_never_yields_the_platform_route() -> None:
    with pytest.raises(AiProviderDisabledError):
        await resolving(assigned(kind=ProviderKind.OPENAI, disabled=True)).resolve(
            WORKSPACE_ID, Purpose.TRANSCRIBE, platform_allowed=True
        )


async def test_the_platform_dictation_route_is_offline_and_never_the_generation_model() -> None:
    route = await resolving().resolve(WORKSPACE_ID, Purpose.TRANSCRIBE, platform_allowed=True)

    assert route is not None
    assert (route.source, route.offline, route.model, route.usd_per_minute) == (
        RouteSource.PLATFORM,
        True,
        "fake",
        None,
    )


@pytest.mark.parametrize(
    ("transcribe", "platform_allowed"),
    [(None, True), (FAKE_DICTATION, False)],
)
async def test_without_a_platform_dictation_or_for_an_operator_there_is_no_route(
    transcribe: PlatformTranscription | None, platform_allowed: bool
) -> None:
    route = await resolving(transcribe=transcribe).resolve(
        WORKSPACE_ID, Purpose.TRANSCRIBE, platform_allowed=platform_allowed
    )

    assert route is None


async def test_generation_and_agent_routes_do_not_depend_on_the_dictation_route() -> None:
    resolver = resolving(transcribe=None, agent_fallback=False)

    generate = await resolver.resolve(WORKSPACE_ID, Purpose.GENERATE, platform_allowed=True)
    agent = await resolver.resolve(WORKSPACE_ID, Purpose.AGENT, platform_allowed=True)

    assert generate is not None
    assert generate.model == "gpt-4o-mini"
    assert agent is None


@pytest.mark.parametrize(
    ("provider", "dictation", "agent_fallback", "expected"),
    [
        ("fake", True, True, FAKE_DICTATION),
        ("fake", False, True, None),
        ("fake", True, False, None),
        ("disabled", True, True, None),
    ],
)
def test_the_platform_dictation_route_follows_its_own_three_switches(
    provider: str, dictation: bool, agent_fallback: bool, expected: PlatformTranscription | None
) -> None:
    ai = AiSettings(
        _env_file=None,
        PLATFORM_TRANSCRIBE_PROVIDER=provider,
        PLATFORM_AI_FALLBACK_AGENT=agent_fallback,
        PLATFORM_AI_FALLBACK=False,
    )
    assistant = AssistantSettings(_env_file=None, ASSISTANT_DICTATION=dictation)

    assert platform_transcription(ai, assistant, GenerationSettings(_env_file=None)) == expected


def test_a_dictation_price_per_minute_is_its_only_cost_source() -> None:
    openai = ProviderKind.OPENAI
    priced = has_cost_source(openai, None, Purpose.TRANSCRIBE, None)
    per_minute = has_cost_source(openai, None, Purpose.TRANSCRIBE, Decimal(1))
    token_priced = has_cost_source(openai, Decimal(1), Purpose.TRANSCRIBE, None)

    assert (priced, per_minute, token_priced) == (False, True, False)


def test_the_probe_clip_is_one_second_of_16_khz_mono_16_bit_silence() -> None:
    clip = silent_wav()

    with wave.open(BytesIO(clip)) as reader:
        shape = (reader.getframerate(), reader.getnchannels(), reader.getsampwidth())
        frames = reader.getnframes()
        silent = not any(reader.readframes(frames))

    assert (len(clip), shape, frames, silent) == (32044, (16000, 1, 2), 16000, True)


@pytest.mark.parametrize(
    ("base_url", "routed"),
    [
        ("https://openrouter.ai/api/v1", True),
        ("https://eu.openrouter.ai/api/v1", True),
        ("https://notopenrouter.ai/api/v1", False),
        ("https://openrouter.ai.attacker.example/v1", False),
        ("https://api.openai.com/v1", False),
    ],
)
def test_platform_dictation_through_openrouter_only_on_openrouters_own_host(
    base_url: str, routed: bool
) -> None:
    ai = AiSettings(_env_file=None, PLATFORM_TRANSCRIBE_PROVIDER="openrouter")
    assistant = AssistantSettings(_env_file=None, ASSISTANT_DICTATION=True)
    generation = GenerationSettings(
        _env_file=None,
        GENERATION_PROVIDER="openai",
        GENERATION_BASE_URL=base_url,
        GENERATION_API_KEY="sk-or-test-key-0000000000",
        GENERATION_MODEL="m",
    )

    route = platform_transcription(ai, assistant, generation)

    assert (route is not None) is routed
    if route is not None:
        assert (route.kind, route.model, route.usd_per_minute) == (
            ProviderKind.OPENROUTER,
            "openai/whisper-large-v3",
            Decimal("0.001"),
        )
