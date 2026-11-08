from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from src.app.application.common.ports.step_generator import GeneratorUnavailableError

if TYPE_CHECKING:
    from decimal import Decimal

    from src.app.domain.ai.providers import ProviderFailure, ProviderKind


class ProviderError(GeneratorUnavailableError):
    def __init__(self, reason: ProviderFailure, retry_after: int | None = None) -> None:
        super().__init__(reason.value)
        self.reason = reason
        self.retry_after = retry_after


class ProbeOutcome(StrEnum):
    OK = "ok"
    INSUFFICIENT_FUNDS = "insufficient_funds"
    INVALID_KEY = "invalid_key"
    RATE_LIMITED = "rate_limited"
    PROVIDER_DOWN = "provider_down"
    MODEL_REJECTED = "model_rejected"
    NO_STRUCTURED_OUTPUT = "no_structured_output"


@dataclass(frozen=True, slots=True)
class ProbeTarget:
    kind: ProviderKind
    endpoint: str
    pinned: bool
    model: str
    max_output_tokens: int


@dataclass(frozen=True, slots=True)
class ProbeResult:
    outcome: ProbeOutcome
    latency_ms: int
    reply: str | None
    cost_usd: Decimal | None
    balance_usd: Decimal | None


class ProviderProbe(ABC):
    @abstractmethod
    async def probe(self, target: ProbeTarget, key: str) -> ProbeResult: ...
