from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from decimal import Decimal

    from src.app.application.common.ports.ai_models import (
        Caller,
        ProbeResult,
        ProbeTarget,
        Route,
    )
    from src.app.domain.assistant.audio import AudioContainer


@dataclass(frozen=True, slots=True)
class Audio:
    data: bytes = field(repr=False)
    container: AudioContainer
    duration_ms: int


@dataclass(frozen=True, slots=True)
class Transcribed:
    text: str = field(repr=False)
    billed_ms: int


class Transcriber(ABC):
    @abstractmethod
    async def transcribe(self, route: Route, caller: Caller, audio: Audio) -> Transcribed: ...


class TranscriptionProbe(ABC):
    @abstractmethod
    async def probe(
        self, target: ProbeTarget, key: str, usd_per_minute: Decimal | None
    ) -> ProbeResult: ...
