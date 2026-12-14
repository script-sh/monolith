from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import text

from src.app.domain.fleet.recommendations import (
    ManagedPackages,
    RecommendationStore,
    RuleTotal,
    StoredRecommendation,
)

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.domain.fleet.hygiene import Recommendation
    from src.app.domain.workspaces.value_objects import WorkspaceId

_COLUMNS: Final = (
    "r.machine_id, r.rule, r.subject, r.grp, r.confidence, r.evidence, r.step, r.saves_mb, "
    "r.evidence_key, r.computed_at, (d.machine_id IS NOT NULL) AS dismissed"
)
_JOIN: Final = (
    "FROM machine_recommendations r LEFT JOIN recommendation_dismissals d "
    "ON d.machine_id = r.machine_id AND d.rule = r.rule AND d.subject = r.subject "
    "AND d.evidence_key = r.evidence_key"
)
_CLEAR: Final = text("DELETE FROM machine_recommendations WHERE machine_id = :machine")
_INSERT: Final = text(
    "INSERT INTO machine_recommendations (machine_id, workspace_id, rule, subject, grp, "
    "confidence, evidence, step, saves_mb, evidence_key, computed_at) VALUES (:machine, "
    ":workspace, :rule, :subject, :grp, :confidence, CAST(:evidence AS jsonb), "
    "CAST(:step AS jsonb), :saves, :key, :at)"
)
_STALE_DISMISSALS: Final = text(
    "DELETE FROM recommendation_dismissals d WHERE d.machine_id = :machine AND NOT EXISTS ("
    "SELECT 1 FROM machine_recommendations r WHERE r.machine_id = d.machine_id "
    "AND r.rule = d.rule AND r.subject = d.subject AND r.evidence_key = d.evidence_key)"
)
_OF_MACHINE: Final = text(
    f"SELECT {_COLUMNS} {_JOIN} WHERE r.machine_id = :machine "
    "AND (CAST(:grp AS text) IS NULL OR r.grp = :grp) "
    "AND (:all OR d.machine_id IS NULL) ORDER BY r.grp, r.rule, r.subject"
)
_ONE: Final = text(
    f"SELECT {_COLUMNS} {_JOIN} WHERE r.machine_id = :machine AND r.rule = :rule "
    "AND r.subject = :subject"
)
_DISMISS: Final = text(
    "INSERT INTO recommendation_dismissals (machine_id, rule, subject, evidence_key, "
    "dismissed_by, reason, dismissed_at) VALUES (:machine, :rule, :subject, :key, :user, "
    ":reason, :at) ON CONFLICT (machine_id, rule, subject) DO UPDATE SET "
    "evidence_key = EXCLUDED.evidence_key, dismissed_by = EXCLUDED.dismissed_by, "
    "reason = EXCLUDED.reason, dismissed_at = EXCLUDED.dismissed_at"
)
_TOTALS: Final = text(
    "SELECT r.rule, r.grp, count(DISTINCT r.machine_id), count(*), "
    "coalesce(sum(r.saves_mb), 0) "
    "FROM machine_recommendations r JOIN machines m ON m.id = r.machine_id "
    "AND m.revoked_at IS NULL LEFT JOIN recommendation_dismissals d "
    "ON d.machine_id = r.machine_id AND d.rule = r.rule AND d.subject = r.subject "
    "AND d.evidence_key = r.evidence_key "
    "WHERE r.workspace_id = :workspace AND d.machine_id IS NULL "
    "GROUP BY r.rule, r.grp ORDER BY r.grp, r.rule"
)
_IN_WORKSPACE: Final = text(
    f"SELECT {_COLUMNS} {_JOIN} JOIN machines m ON m.id = r.machine_id AND m.revoked_at IS NULL "
    "WHERE r.workspace_id = :workspace AND r.rule = :rule AND r.subject = ANY(:subjects) "
    "AND r.machine_id = ANY(:machines) AND d.machine_id IS NULL ORDER BY r.machine_id, r.subject"
)


def _stored(row: Sequence[Any]) -> StoredRecommendation:
    (
        machine_id,
        rule,
        subject,
        group,
        confidence,
        evidence,
        step,
        saves_mb,
        evidence_key,
        computed_at,
        dismissed,
    ) = row
    return StoredRecommendation(
        machine_id=machine_id,
        rule=rule,
        subject=subject,
        group=group,
        confidence=confidence,
        evidence=evidence,
        step=step,
        saves_mb=saves_mb,
        evidence_key=evidence_key,
        computed_at=computed_at,
        dismissed=bool(dismissed),
    )


class SqlAlchemyRecommendationStore(RecommendationStore):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def replace(
        self,
        machine_id: uuid.UUID,
        workspace_id: WorkspaceId,
        found: list[Recommendation],
        computed_at: datetime,
    ) -> None:
        await self._session.execute(_CLEAR, {"machine": machine_id})
        if found:
            await self._session.execute(
                _INSERT,
                [
                    {
                        "machine": machine_id,
                        "workspace": workspace_id.value,
                        "rule": item.rule.value,
                        "subject": item.subject,
                        "grp": item.group,
                        "confidence": item.confidence,
                        "evidence": json.dumps(item.evidence, default=str),
                        "step": None if item.step is None else json.dumps(item.step),
                        "saves": item.saves_mb,
                        "key": item.evidence_key,
                        "at": computed_at,
                    }
                    for item in found
                ],
            )
        await self._session.execute(_STALE_DISMISSALS, {"machine": machine_id})

    async def of_machine(
        self, machine_id: uuid.UUID, group: str | None, *, include_dismissed: bool
    ) -> list[StoredRecommendation]:
        rows = await self._session.execute(
            _OF_MACHINE, {"machine": machine_id, "grp": group, "all": include_dismissed}
        )
        return [_stored(row) for row in rows.all()]

    async def get(
        self, machine_id: uuid.UUID, rule: str, subject: str
    ) -> StoredRecommendation | None:
        row = (
            await self._session.execute(
                _ONE, {"machine": machine_id, "rule": rule, "subject": subject}
            )
        ).first()
        return None if row is None else _stored(row)

    async def dismiss(
        self,
        machine_id: uuid.UUID,
        recommendation: StoredRecommendation,
        user_id: int,
        reason: str | None,
        at: datetime,
    ) -> None:
        await self._session.execute(
            _DISMISS,
            {
                "machine": machine_id,
                "rule": recommendation.rule,
                "subject": recommendation.subject,
                "key": recommendation.evidence_key,
                "user": user_id,
                "reason": reason,
                "at": at,
            },
        )

    async def totals(self, workspace_id: WorkspaceId) -> list[RuleTotal]:
        rows = await self._session.execute(_TOTALS, {"workspace": workspace_id.value})
        return [
            RuleTotal(rule, group, machines, findings, int(saves))
            for rule, group, machines, findings, saves in rows.all()
        ]

    async def in_workspace(
        self,
        workspace_id: WorkspaceId,
        rule: str,
        subjects: list[str],
        machine_ids: list[uuid.UUID],
    ) -> list[StoredRecommendation]:
        rows = await self._session.execute(
            _IN_WORKSPACE,
            {
                "workspace": workspace_id.value,
                "rule": rule,
                "subjects": subjects,
                "machines": machine_ids,
            },
        )
        return [_stored(row) for row in rows.all()]


_MANAGED: Final = text(
    "WITH applied AS ("
    " SELECT e.version_id FROM pull_events e WHERE e.identity_key = :key AND e.pulled_at > :since"
    " UNION"
    " SELECT j.version_id FROM jobs j WHERE j.machine_id = :machine AND j.kind = 'apply'"
    " AND j.state = 'finished' AND j.finished_at > :since"
    ") SELECT DISTINCT n FROM applied a"
    " JOIN playbook_version_steps vs ON vs.version_id = a.version_id"
    " JOIN steps s ON s.hash_id = vs.step_id"
    " CROSS JOIN LATERAL unnest(ARRAY[s.payload->>'name', s.payload->'names'->>'apt',"
    " s.payload->'names'->>'apk']) AS n WHERE s.payload->>'module' = 'package' AND n IS NOT NULL"
)


class SqlAlchemyManagedPackages(ManagedPackages):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def of(self, machine_id: uuid.UUID, since: datetime) -> frozenset[str]:
        rows = await self._session.execute(
            _MANAGED, {"key": f"host:{machine_id}", "machine": machine_id, "since": since}
        )
        return frozenset(name for (name,) in rows.all())
