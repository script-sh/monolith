from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from decimal import Decimal

    from src.app.application.common.ports.ai_models import ProbeResult, ProbeTarget


class TranscriptionProbe(ABC):
    @abstractmethod
    async def probe(
        self, target: ProbeTarget, key: str, usd_per_minute: Decimal | None
    ) -> ProbeResult: ...
