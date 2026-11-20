from __future__ import annotations

import struct
import time
from typing import TYPE_CHECKING, Final

import openai

from src.app.application.ai.budget import cost_of_audio
from src.app.application.common.ports.ai_models import ProbeOutcome, ProbeResult
from src.app.application.common.ports.transcriber import TranscriptionProbe
from src.app.infrastructure.ai.clients import ModelSpec
from src.app.infrastructure.ai.errors import Failure, classify

if TYPE_CHECKING:
    from decimal import Decimal

    from src.app.application.common.ports.ai_models import ProbeTarget
    from src.app.infrastructure.ai.clients import Transport

SAMPLE_RATE: Final = 16_000
PROBE_SECONDS: Final = 1
PROBE_AUDIO_MS: Final = 1000
PROBE_ESSENCE: Final = "audio/wav"
PROBE_FILENAME: Final = "probe.wav"
_OUTCOME_OF: Final = {
    Failure.INSUFFICIENT_FUNDS: ProbeOutcome.INSUFFICIENT_FUNDS,
    Failure.INVALID_KEY: ProbeOutcome.INVALID_KEY,
    Failure.RATE_LIMITED: ProbeOutcome.RATE_LIMITED,
    Failure.PROVIDER_DOWN: ProbeOutcome.PROVIDER_DOWN,
    Failure.MODEL_REJECTED: ProbeOutcome.MODEL_REJECTED,
}


def silent_wav() -> bytes:
    data = bytes(SAMPLE_RATE * PROBE_SECONDS * 2)
    header = (
        b"RIFF"
        + struct.pack("<I", 36 + len(data))
        + b"WAVEfmt "
        + struct.pack("<IHHIIHH", 16, 1, 1, SAMPLE_RATE, SAMPLE_RATE * 2, 2, 16)
        + b"data"
        + struct.pack("<I", len(data))
    )
    return header + data


class OpenAiTranscriptionProbe(TranscriptionProbe):
    def __init__(self, transport: Transport, *, timeout_seconds: float) -> None:
        self._transport = transport
        self._timeout_seconds = timeout_seconds

    async def probe(
        self, target: ProbeTarget, key: str, usd_per_minute: Decimal | None
    ) -> ProbeResult:
        spec = ModelSpec(
            kind=target.kind,
            endpoint=target.endpoint,
            key=key,
            model=target.model,
            max_output_tokens=target.max_output_tokens,
            timeout_seconds=self._timeout_seconds,
            pinned=target.pinned,
            max_retries=0,
        )
        started = time.monotonic()
        try:
            text = await self._transcribe(spec)
        except Exception as failure:
            outcome = _OUTCOME_OF[classify(failure)[0]]
            return ProbeResult(outcome, self._since(started), None, None, None)
        if not isinstance(text, str):
            return ProbeResult(
                ProbeOutcome.NO_STRUCTURED_OUTPUT, self._since(started), None, None, None
            )
        return ProbeResult(
            ProbeOutcome.OK,
            self._since(started),
            None,
            cost_of_audio(PROBE_AUDIO_MS, usd_per_minute),
            None,
            audio_ms=PROBE_AUDIO_MS,
        )

    async def _transcribe(self, spec: ModelSpec) -> object:
        http_client = self._transport.client(spec)
        async with http_client:
            client = openai.AsyncOpenAI(
                api_key=spec.key,
                base_url=spec.endpoint,
                http_client=http_client,
                max_retries=0,
                timeout=spec.timeout_seconds,
            )
            answer = await client.audio.transcriptions.create(
                model=spec.model,
                file=(PROBE_FILENAME, silent_wav(), PROBE_ESSENCE),
                response_format="json",
            )
        return getattr(answer, "text", None)

    @staticmethod
    def _since(started: float) -> int:
        return int((time.monotonic() - started) * 1000)
