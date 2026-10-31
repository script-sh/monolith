"""Whatever turns a version's steps into prose for its owner (`EXPLAIN_SPEC.md`).

The answer is untrusted, like a generator's: the use case bounds it and holds it to the version.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class ExplanationRequest:
    targets: tuple[str, ...]
    context: dict[str, Any]
    # Each step's payload document, in order; the position is the step's index.
    steps: tuple[dict[str, Any], ...]


@dataclass(frozen=True, slots=True)
class StepExplanation:
    index: int
    text: str


@dataclass(frozen=True, slots=True)
class ExplanationAnswer:
    summary: str = ""
    steps: tuple[StepExplanation, ...] = ()
    cautions: tuple[str, ...] = ()
    refusal: str | None = None


class ScriptExplainer(ABC):
    @property
    @abstractmethod
    def available(self) -> bool: ...

    @property
    @abstractmethod
    def identity(self) -> str:
        """Provider and model, so a cached explanation is never served by a different one."""

    @abstractmethod
    async def explain(self, request: ExplanationRequest) -> ExplanationAnswer:
        """Raises `GeneratorUnavailableError` on any provider failure."""
