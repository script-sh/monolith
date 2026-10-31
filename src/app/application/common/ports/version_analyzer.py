"""Whatever judges what a version means to do (`ANALYSIS_SPEC.md` V9). Untrusted like every
provider answer: the use case bounds it and holds the verdict to its own findings."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class AnalysisRequest:
    targets: tuple[str, ...]
    context: dict[str, Any]
    steps: tuple[dict[str, Any], ...]


@dataclass(frozen=True, slots=True)
class AnalyzerFinding:
    step_index: int | None
    severity: str
    category: str
    message: str


@dataclass(frozen=True, slots=True)
class AnalysisAnswer:
    verdict: str = "info"
    risk_score: int = 0
    summary: str = ""
    findings: tuple[AnalyzerFinding, ...] = ()


class VersionAnalyzer(ABC):
    @property
    @abstractmethod
    def available(self) -> bool: ...

    @property
    @abstractmethod
    def identity(self) -> str:
        """Provider and model; part of what makes two analyses interchangeable (V5)."""

    @abstractmethod
    async def analyze(self, request: AnalysisRequest) -> AnalysisAnswer:
        """Raises `GeneratorUnavailableError` on any provider failure."""
