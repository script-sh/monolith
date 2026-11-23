from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import JSONB

from src.app.domain.change_requests.request import (
    ChangeRequest,
    ChangeRequestRepository,
    Provenance,
    RequestKind,
    RequestState,
    RolloutState,
)
from src.app.domain.workspaces.value_objects import WorkspaceId

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence
    from datetime import datetime

    from sqlalchemy.engine import RowMapping
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.domain.change_requests.request import NewChangeRequest

_SELECT: Final = (
    "SELECT r.*, o.name AS operator_name, coalesce(p.title, r.title) AS playbook_title, "
    "u.username, ru.username AS requested_for_username "
    "FROM change_requests r JOIN operators o ON o.id = r.operator_id "
    "LEFT JOIN playbooks p ON p.id = r.playbook_id "
    "LEFT JOIN users u ON u.id = r.decided_by_user_id "
    "LEFT JOIN users ru ON ru.id = r.requested_for_user_id "
)


def _request(row: RowMapping) -> ChangeRequest:
    return ChangeRequest(
        id=row["id"],
        workspace_id=WorkspaceId(row["workspace_id"]),
        operator_id=row["operator_id"],
        operator_name=row["operator_name"],
        playbook_id=row["playbook_id"],
        playbook_title=row["playbook_title"],
        base_version_id=row["base_version_id"],
        restored_from_version_id=row["restored_from_version_id"],
        steps=row["steps"],
        rollout=row["rollout"],
        rationale=row["rationale"],
        state=RequestState(row["state"]),
        superseded_by=row["superseded_by"],
        decided_by_user_id=row["decided_by_user_id"],
        decided_by_username=row["username"],
        decided_at=row["decided_at"],
        reason=row["reason"],
        version_id=row["version_id"],
        rollout_state=RolloutState(row["rollout_state"]),
        rollout_reason=row["rollout_reason"],
        dispatch_id=row["dispatch_id"],
        created_at=row["created_at"],
        kind=RequestKind(row["kind"]),
        title=row["title"],
        requested_for_user_id=row["requested_for_user_id"],
        requested_for_username=row["requested_for_username"],
        provenance=None if row["provenance"] is None else Provenance.of(row["provenance"]),
    )


class SqlAlchemyChangeRequestRepository(ChangeRequestRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, request: NewChangeRequest) -> None:
        await self._session.execute(
            text(
                "INSERT INTO change_requests (id, workspace_id, operator_id, playbook_id, "
                "base_version_id, restored_from_version_id, steps, rollout, rationale, state, "
                "rollout_state, kind, title, requested_for_user_id, provenance) VALUES (:id, "
                ":workspace, :operator, :playbook, :base, :restored, :steps, :rollout, "
                ":rationale, 'pending', 'none', :kind, :title, :requested_for, :provenance)"
            ).bindparams(
                bindparam("steps", type_=JSONB),
                bindparam("rollout", type_=JSONB),
                bindparam("provenance", type_=JSONB),
            ),
            {
                "id": request.id,
                "workspace": request.workspace_id.value,
                "operator": request.operator_id,
                "playbook": request.playbook_id,
                "base": request.base_version_id,
                "restored": request.restored_from_version_id,
                "steps": request.steps,
                "rollout": request.rollout,
                "rationale": request.rationale,
                "kind": request.kind.value,
                "title": request.title,
                "requested_for": request.requested_for_user_id,
                "provenance": None if request.provenance is None else request.provenance.document(),
            },
        )

    async def get(self, request_id: uuid.UUID) -> ChangeRequest | None:
        row = (
            (await self._session.execute(text(_SELECT + "WHERE r.id = :id"), {"id": request_id}))
            .mappings()
            .first()
        )
        return None if row is None else _request(row)

    async def page(
        self,
        workspace_id: WorkspaceId,
        *,
        operator_id: uuid.UUID | None,
        state: RequestState | None,
        limit: int,
        offset: int,
        requested_for_user_id: int | None = None,
        hidden_from_user_id: int | None = None,
    ) -> tuple[list[ChangeRequest], int]:
        conditions = ["r.workspace_id = :workspace"]
        parameters: dict[str, Any] = {"workspace": workspace_id.value}
        if requested_for_user_id is not None:
            conditions.append("r.requested_for_user_id = :requested_for")
            parameters["requested_for"] = requested_for_user_id
        if hidden_from_user_id is not None:
            conditions.append(
                "(r.requested_for_user_id IS NULL OR r.requested_for_user_id = :viewer "
                "OR r.state IN ('approved', 'rejected'))"
            )
            parameters["viewer"] = hidden_from_user_id
        if operator_id is not None:
            conditions.append("r.operator_id = :operator")
            parameters["operator"] = operator_id
        if state is not None:
            conditions.append("r.state = :state")
            parameters["state"] = state.value
        where = "WHERE " + " AND ".join(conditions) + " "
        total = await self._session.scalar(
            text("SELECT count(*) FROM change_requests r " + where), parameters
        )
        rows = (
            await self._session.execute(
                text(
                    _SELECT + where + "ORDER BY r.created_at DESC, r.id LIMIT :limit OFFSET :offset"
                ),
                {**parameters, "limit": limit, "offset": offset},
            )
        ).mappings()
        return [_request(row) for row in rows], int(total or 0)

    async def count_pending(
        self, operator_id: uuid.UUID, *, requested_for_user_id: int | None = None
    ) -> int:
        return int(
            await self._session.scalar(
                text(
                    "SELECT count(*) FROM change_requests r "
                    "LEFT JOIN playbooks p ON p.id = r.playbook_id WHERE r.operator_id = :operator "
                    "AND r.state = 'pending' AND (r.kind = 'create' OR p.deleted_at IS NULL) "
                    "AND (CAST(:person AS bigint) IS NULL OR r.requested_for_user_id = :person)"
                ),
                {"operator": operator_id, "person": requested_for_user_id},
            )
            or 0
        )

    async def move(
        self,
        request_id: uuid.UUID,
        to: RequestState,
        *,
        operator_id: uuid.UUID | None = None,
        playbook_id: uuid.UUID | None = None,
        superseded_by: uuid.UUID | None = None,
        kind: RequestKind | None = None,
    ) -> bool:
        conditions = ["id = :id", "state = 'pending'"]
        parameters: dict[str, Any] = {"id": request_id, "to": to.value, "by": superseded_by}
        if operator_id is not None:
            conditions.append("operator_id = :operator")
            parameters["operator"] = operator_id
        if playbook_id is not None:
            conditions.append("playbook_id = :playbook")
            parameters["playbook"] = playbook_id
        if kind is not None:
            conditions.append("kind = :kind")
            parameters["kind"] = kind.value
        row = (
            await self._session.execute(
                text(
                    "UPDATE change_requests SET state = :to, superseded_by = :by WHERE "
                    + " AND ".join(conditions)
                    + " RETURNING id"
                ),
                parameters,
            )
        ).first()
        return row is not None

    async def decide(
        self,
        request_id: uuid.UUID,
        to: RequestState,
        *,
        by: int,
        reason: str | None,
        at: datetime,
        version_id: uuid.UUID | None,
        rollout_state: RolloutState,
        playbook_id: uuid.UUID | None = None,
    ) -> bool:
        row = (
            await self._session.execute(
                text(
                    "UPDATE change_requests SET state = :to, decided_by_user_id = :by, "
                    "decided_at = :at, reason = :reason, version_id = :version, "
                    "rollout_state = :rollout, playbook_id = coalesce(:playbook, playbook_id) "
                    "WHERE id = :id AND state = 'pending' RETURNING id"
                ),
                {
                    "to": to.value,
                    "by": by,
                    "at": at,
                    "reason": reason,
                    "version": version_id,
                    "rollout": rollout_state.value,
                    "playbook": playbook_id,
                    "id": request_id,
                },
            )
        ).first()
        return row is not None

    async def settle_rollout(
        self,
        request_id: uuid.UUID,
        to: RolloutState,
        *,
        reason: str | None,
        dispatch_id: uuid.UUID | None = None,
        skipped: Sequence[dict[str, str]] = (),
    ) -> bool:
        row = (
            await self._session.execute(
                text(
                    "UPDATE change_requests SET rollout_state = :to, rollout_reason = :reason, "
                    "dispatch_id = :dispatch, "
                    "rollout = jsonb_set(rollout, '{skipped}', :skipped) "
                    "WHERE id = :id AND rollout_state = 'waiting' RETURNING id"
                ).bindparams(bindparam("skipped", type_=JSONB)),
                {
                    "to": to.value,
                    "reason": reason,
                    "dispatch": dispatch_id,
                    "skipped": list(skipped),
                    "id": request_id,
                },
            )
        ).first()
        return row is not None

    async def waiting_for(self, version_id: uuid.UUID) -> list[uuid.UUID]:
        rows = await self._session.execute(
            text(
                "SELECT id FROM change_requests WHERE version_id = :version "
                "AND rollout_state = 'waiting' ORDER BY id"
            ),
            {"version": version_id},
        )
        return [row[0] for row in rows]

    async def waiting_overdue(self) -> list[uuid.UUID]:
        rows = await self._session.execute(
            text(
                "SELECT r.id FROM change_requests r "
                "LEFT JOIN version_approvals a ON a.version_id = r.version_id "
                "LEFT JOIN workspace_policies w ON w.workspace_id = r.workspace_id "
                "WHERE r.rollout_state = 'waiting' AND r.decided_at < now() - interval '1 minute' "
                "AND (a.version_id IS NULL OR a.state <> 'pending' "
                "OR NOT coalesce(w.four_eyes, false)) ORDER BY r.id LIMIT 200"
            )
        )
        return [row[0] for row in rows]

    async def waiting_in(self, workspace_id: WorkspaceId) -> list[uuid.UUID]:
        rows = await self._session.execute(
            text(
                "SELECT id FROM change_requests WHERE workspace_id = :workspace "
                "AND rollout_state = 'waiting' ORDER BY id"
            ),
            {"workspace": workspace_id.value},
        )
        return [row[0] for row in rows]

    async def withdraw_pending(
        self, *, operator_id: uuid.UUID | None = None, playbook_id: uuid.UUID | None = None
    ) -> int:
        column, value = (
            ("operator_id", operator_id) if operator_id else ("playbook_id", playbook_id)
        )
        rows = await self._session.execute(
            text(
                "UPDATE change_requests SET state = 'withdrawn' WHERE id IN (SELECT id FROM "
                f"change_requests WHERE {column} = :value AND state = 'pending' ORDER BY id "
                "FOR UPDATE) RETURNING id"
            ),
            {"value": value},
        )
        return len(rows.all())

    async def cancel_waiting(
        self,
        *,
        workspace_id: WorkspaceId | None = None,
        operator_id: uuid.UUID | None = None,
        reason: str,
    ) -> int:
        column, value = (
            ("operator_id", operator_id)
            if operator_id is not None
            else ("workspace_id", None if workspace_id is None else workspace_id.value)
        )
        rows = await self._session.execute(
            text(
                "UPDATE change_requests SET rollout_state = 'cancelled', rollout_reason = :reason "
                f"WHERE id IN (SELECT id FROM change_requests WHERE {column} = :value "
                "AND rollout_state = 'waiting' ORDER BY id FOR UPDATE) RETURNING id"
            ),
            {"value": value, "reason": reason},
        )
        return len(rows.all())

    async def jobs_of(self, request_id: uuid.UUID) -> list[dict[str, Any]]:
        rows = await self._session.execute(
            text(
                "SELECT j.id, j.machine_id, m.name, j.state, j.outcome, j.error, j.steps "
                "FROM jobs j JOIN machines m ON m.id = j.machine_id "
                "WHERE j.change_request_id = :id ORDER BY m.name"
            ),
            {"id": request_id},
        )
        return [
            {
                "job_id": str(row[0]),
                "machine_id": str(row[1]),
                "machine_name": row[2],
                "state": row[3],
                "outcome": row[4],
                "error": row[5],
                "steps": None if row[6] is None else row[6].get("items", []),
            }
            for row in rows
        ]
