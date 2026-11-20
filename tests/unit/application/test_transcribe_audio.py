from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, cast

import pytest

from src.app.application.ai.errors import AiProviderDownError, AiRateLimitedError
from src.app.application.assistant.transcribe import DictationAdmission, TranscribeAudio
from src.app.application.common.ports.ai_models import ProviderError, Route, RouteSource
from src.app.application.common.ports.transcriber import Audio, Transcribed, Transcriber
from src.app.domain.ai.assignments import Purpose
from src.app.domain.ai.providers import ProviderFailure, ProviderKind
from src.app.domain.assistant.errors import (
    AudioTooLongError,
    AudioTooShortError,
    UnsupportedAudioError,
)
from src.app.infrastructure.ai.transcriber import FakeTranscriber
from tests.ai_doubles import WORKSPACE
from tests.webm_builder import clip_of_length

if TYPE_CHECKING:
    from src.app.application.common.ports.ai_models import Caller


class Recording(Transcriber):
    def __init__(self, text: str = "hello", billed_ms: int | None = None) -> None:
        self.text = text
        self.billed_ms = billed_ms
        self.heard: list[Audio] = []
        self.failure: Exception | None = None

    async def transcribe(self, route: Route, caller: Caller, audio: Audio) -> Transcribed:
        self.heard.append(audio)
        if self.failure is not None:
            raise self.failure
        return Transcribed(
            self.text, audio.duration_ms if self.billed_ms is None else self.billed_ms
        )


def admission(*, offline: bool = False) -> DictationAdmission:
    route = Route(
        source=RouteSource.PLATFORM if offline else RouteSource.WORKSPACE,
        workspace_id=WORKSPACE,
        purpose=Purpose.TRANSCRIBE,
        kind=None if offline else ProviderKind.OPENAI,
        model="m",
        max_output_tokens=4096,
        identity="x",
    )
    return DictationAdmission(WORKSPACE, 1, route)


def use_case(real: Transcriber, offline: Transcriber | None = None) -> TranscribeAudio:
    nothing = cast("Any", None)
    return TranscribeAudio(
        nothing,
        nothing,
        nothing,
        nothing,
        real,
        offline or FakeTranscriber(),
        nothing,
        enabled=True,
    )


@pytest.mark.parametrize(
    ("milliseconds", "refusal"),
    [
        (499, AudioTooShortError),
        (500, None),
        (120_000, None),
        (121_000, None),
        (121_001, AudioTooLongError),
    ],
)
async def test_the_length_limits_hold_at_their_exact_edges(
    milliseconds: int, refusal: type[Exception] | None
) -> None:
    heard = Recording()
    audio = clip_of_length(milliseconds)

    if refusal is None:
        done = await use_case(heard).complete(admission(), "audio/webm", audio)
        assert done.seconds == -(-milliseconds // 1000)
        assert heard.heard[0].duration_ms == milliseconds
    else:
        with pytest.raises(refusal):
            await use_case(heard).complete(admission(), "audio/webm", audio)
        assert heard.heard == []


async def test_a_type_that_disagrees_with_the_bytes_is_refused_before_any_measurement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def never(data: bytes, container: object) -> int:
        raise AssertionError("measured")

    monkeypatch.setattr("src.app.application.assistant.transcribe.measure", never)

    with pytest.raises(UnsupportedAudioError):
        await use_case(Recording()).complete(
            admission(), "audio/webm", b"\x00\x00\x00\x18ftypmp42" + bytes(40)
        )


async def test_the_measurement_runs_off_the_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[str] = []
    original = asyncio.to_thread

    async def recording(function: Any, *args: Any) -> Any:
        called.append(function.__name__)
        return await original(function, *args)

    monkeypatch.setattr("src.app.application.assistant.transcribe.asyncio.to_thread", recording)

    await use_case(Recording()).complete(admission(), "audio/webm", clip_of_length(1000))

    assert called == ["measure"]


async def test_the_billed_length_is_what_is_reported_and_the_text_is_cleaned() -> None:
    heard = Recording("  a \x00 b ", billed_ms=130_000)

    done = await use_case(heard).complete(admission(), "audio/webm", clip_of_length(60_000))

    assert (done.text, done.seconds) == ("a b", 130)


async def test_an_offline_route_never_reaches_the_paid_transcriber() -> None:
    paid = Recording()

    done = await use_case(paid).complete(
        admission(offline=True), "audio/webm", clip_of_length(2500)
    )

    assert paid.heard == []
    assert (done.seconds, "3 seconds" in done.text) == (3, True)


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        (ProviderFailure.RATE_LIMITED, AiRateLimitedError),
        (ProviderFailure.PROVIDER_DOWN, AiProviderDownError),
    ],
)
async def test_a_provider_failure_becomes_the_documented_refusal_without_its_body(
    reason: ProviderFailure, expected: type[Exception]
) -> None:
    heard = Recording()
    heard.failure = ProviderError(reason, 12)

    with pytest.raises(expected) as refused:
        await use_case(heard).complete(admission(), "audio/webm", clip_of_length(1000))

    assert getattr(refused.value, "retry_after_seconds", 12) == 12
