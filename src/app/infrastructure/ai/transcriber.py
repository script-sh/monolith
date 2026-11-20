from __future__ import annotations

import logging
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Final

import openai

from src.app.application.ai.budget import cost_of_audio
from src.app.application.common.ports.ai_models import ProviderError
from src.app.application.common.ports.transcriber import Audio, Transcribed, Transcriber
from src.app.domain.ai.providers import ProviderFailure
from src.app.infrastructure.ai.errors import provider_error
from src.app.infrastructure.ai.meter import CallMeter
from src.app.infrastructure.ai.usage import TokenUsage, count_of

if TYPE_CHECKING:
    from src.app.application.common.ports.ai_allowance import AiAllowance
    from src.app.application.common.ports.ai_ledger import AiLedger
    from src.app.application.common.ports.ai_models import Caller, Route
    from src.app.infrastructure.ai.clients import ModelSpec
    from src.app.infrastructure.ai.model_clients import ModelClients

logger = logging.getLogger(__name__)

DURATION_SLACK_MS: Final = 1000
FILENAME_STEM: Final = "dictation"


class OpenAiTranscriber(Transcriber):
    def __init__(
        self,
        clients: ModelClients,
        ledger: AiLedger,
        allowance: AiAllowance | None,
        *,
        timeout_seconds: float,
    ) -> None:
        self._clients = clients
        self._ledger = ledger
        self._allowance = allowance
        self._timeout_seconds = timeout_seconds

    async def transcribe(self, route: Route, caller: Caller, audio: Audio) -> Transcribed:
        spec = replace(
            await self._clients.spec_for(route, None),
            timeout_seconds=self._timeout_seconds,
            max_retries=0,
        )
        meter = CallMeter(self._ledger, route, caller, None, self._allowance)
        flight = await meter.open(None, cost_of_audio(audio.duration_ms, route.usd_per_minute))
        try:
            answer = await self._call(spec, audio)
            text = getattr(answer, "text", None)
            if not isinstance(text, str):
                raise ProviderError(ProviderFailure.PROVIDER_DOWN)
        except Exception as failure:
            await meter.failed(flight, failure)
            raise provider_error(failure, spec.kind.value) from None
        billed_ms, usage = self._billed(route, audio, getattr(answer, "usage", None))
        await meter.succeeded(
            flight, usage, cost_of_audio(billed_ms, route.usd_per_minute), False, billed_ms
        )
        return Transcribed(text, billed_ms)

    async def _call(self, spec: ModelSpec, audio: Audio) -> Any:
        http_client = self._clients.http_client(spec)
        async with http_client:
            client = openai.AsyncOpenAI(
                api_key=spec.key,
                base_url=spec.endpoint,
                http_client=http_client,
                max_retries=0,
                timeout=spec.timeout_seconds,
            )
            return await client.audio.transcriptions.create(
                model=spec.model,
                file=(
                    f"{FILENAME_STEM}.{audio.container.extension}",
                    audio.data,
                    audio.container.essence,
                ),
                response_format="json",
            )

    @staticmethod
    def _billed(route: Route, audio: Audio, usage: Any) -> tuple[int, TokenUsage]:
        kind = getattr(usage, "type", None)
        if kind == "duration":
            seconds = getattr(usage, "seconds", None)
            reported = (
                int(seconds * 1000) if isinstance(seconds, int | float) and seconds >= 0 else 0
            )
            if reported > audio.duration_ms + DURATION_SLACK_MS:
                logger.warning(
                    "transcription_duration_mismatch",
                    extra={
                        "workspace_id": str(route.workspace_id.value),
                        "container": audio.container.value,
                        "measured_ms": audio.duration_ms,
                        "reported_ms": reported,
                    },
                )
                return reported, TokenUsage()
        if kind == "tokens":
            return audio.duration_ms, TokenUsage(
                input_tokens=count_of(getattr(usage, "input_tokens", None)),
                output_tokens=count_of(getattr(usage, "output_tokens", None)),
            )
        return audio.duration_ms, TokenUsage()


class FakeTranscriber(Transcriber):
    async def transcribe(self, route: Route, caller: Caller, audio: Audio) -> Transcribed:
        seconds = -(-audio.duration_ms // 1000)
        return Transcribed(f"This is a fake dictation of {seconds} seconds.", audio.duration_ms)
