from __future__ import annotations

from typing import TYPE_CHECKING, Any

from src.app.application.common.ports.version_analyzer import (
    AnalysisAnswer,
    AnalyzerFinding,
    VersionAnalyzer,
)
from src.app.infrastructure.generation.openai_generator import text
from src.app.infrastructure.generation.prompt import (
    analysis_schema,
    analysis_system_prompt,
    analysis_user_prompt,
)

if TYPE_CHECKING:
    from src.app.application.common.ports.version_analyzer import AnalysisRequest
    from src.app.infrastructure.generation.openai_generator import OpenAiClient


def _finding(item: Any) -> AnalyzerFinding | None:
    if not isinstance(item, dict) or not isinstance(item.get("message"), str):
        return None
    index = item.get("step_index")
    return AnalyzerFinding(
        step_index=index if isinstance(index, int) and not isinstance(index, bool) else None,
        severity=str(item.get("severity", "")),
        category=str(item.get("category", "")),
        message=item["message"],
    )


class OpenAiVersionAnalyzer(VersionAnalyzer):
    """A refusal is answered as an empty, `info` review: refusing to judge is not a finding, and
    the owner still sees that a model looked."""

    def __init__(self, client: OpenAiClient) -> None:
        self._client = client

    @property
    def available(self) -> bool:
        return True

    @property
    def identity(self) -> str:
        return f"openai:{self._client.model}"

    async def analyze(self, request: AnalysisRequest) -> AnalysisAnswer:
        completion = await self._client.complete(
            system=analysis_system_prompt(),
            user=analysis_user_prompt(request),
            name="analysis",
            schema=analysis_schema(),
        )
        document = completion.document
        raw = document.get("findings")
        items = raw if isinstance(raw, list) else []
        score = document.get("risk_score")
        return AnalysisAnswer(
            verdict=text(document, "verdict") or "info",
            risk_score=score if isinstance(score, int) and not isinstance(score, bool) else 0,
            summary=text(document, "summary"),
            findings=tuple(
                finding for finding in (_finding(item) for item in items) if finding is not None
            ),
        )
