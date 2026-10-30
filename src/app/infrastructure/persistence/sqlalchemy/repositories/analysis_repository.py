from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert

from src.app.domain.playbooks.repositories.analysis_repository import AnalysisRepository
from src.app.domain.playbooks.value_objects.analysis import (
    AnalysisFinding,
    AnalysisStatus,
    Category,
    Severity,
    VersionAnalysis,
)
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.infrastructure.persistence.sqlalchemy.models.analysis_model import (
    VersionAnalysisModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.playbook_model import (
    PlaybookVersionModel,
)

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession


def _finding(document: dict[str, Any]) -> AnalysisFinding:
    return AnalysisFinding(
        step_index=document["step_index"],
        severity=Severity(document["severity"]),
        category=Category(document["category"]),
        message=document["message"],
    )


def _document(finding: AnalysisFinding) -> dict[str, Any]:
    return {
        "step_index": finding.step_index,
        "severity": finding.severity.value,
        "category": finding.category.value,
        "message": finding.message,
    }


def _to_entity(row: VersionAnalysisModel) -> VersionAnalysis:
    return VersionAnalysis(
        version_id=VersionId(row.version_id),
        status=AnalysisStatus(row.status),
        content_key=row.content_key,
        attempts=row.attempts,
        analyzer=row.analyzer,
        verdict=None if row.verdict is None else Severity(row.verdict),
        risk_score=row.risk_score,
        summary=row.summary,
        findings=tuple(_finding(document) for document in row.findings),
    )


class SqlAlchemyAnalysisRepository(AnalysisRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def claim(self, version_id: VersionId, content_key: str) -> VersionAnalysis | None:
        await self._session.execute(
            insert(VersionAnalysisModel)
            .values(
                version_id=version_id.value,
                status=AnalysisStatus.PENDING.value,
                content_key=content_key,
                attempts=0,
                findings=[],
            )
            .on_conflict_do_nothing(index_elements=[VersionAnalysisModel.version_id])
        )
        row = await self._session.scalar(
            select(VersionAnalysisModel)
            .where(VersionAnalysisModel.version_id == version_id.value)
            .with_for_update(skip_locked=True)
        )
        return None if row is None else _to_entity(row)

    async def save(self, analysis: VersionAnalysis) -> None:
        row = await self._session.get(VersionAnalysisModel, analysis.version_id.value)
        if row is None:
            row = VersionAnalysisModel(version_id=analysis.version_id.value)
            self._session.add(row)
        row.status = analysis.status.value
        row.content_key = analysis.content_key
        row.attempts = analysis.attempts
        row.analyzer = analysis.analyzer
        row.verdict = None if analysis.verdict is None else analysis.verdict.value
        row.risk_score = analysis.risk_score
        row.summary = analysis.summary
        row.findings = [_document(finding) for finding in analysis.findings]
        await self._session.flush()

    async def get(self, version_id: VersionId) -> VersionAnalysis | None:
        row = await self._session.get(VersionAnalysisModel, version_id.value)
        return None if row is None else _to_entity(row)

    async def completed_with(self, content_key: str, analyzer: str) -> VersionAnalysis | None:
        row = await self._session.scalar(
            select(VersionAnalysisModel)
            .where(
                VersionAnalysisModel.content_key == content_key,
                VersionAnalysisModel.analyzer == analyzer,
                VersionAnalysisModel.status == AnalysisStatus.COMPLETED.value,
            )
            .limit(1)
        )
        return None if row is None else _to_entity(row)

    async def due(self, *, since: datetime, limit: int) -> list[VersionId]:
        rows = await self._session.scalars(
            select(PlaybookVersionModel.id)
            .outerjoin(
                VersionAnalysisModel, VersionAnalysisModel.version_id == PlaybookVersionModel.id
            )
            .where(
                PlaybookVersionModel.created_at >= since,
                or_(
                    VersionAnalysisModel.version_id.is_(None),
                    VersionAnalysisModel.status == AnalysisStatus.PENDING.value,
                ),
            )
            .order_by(PlaybookVersionModel.created_at)
            .limit(limit)
        )
        return [VersionId(version_id) for version_id in rows]
