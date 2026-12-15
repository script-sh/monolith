from __future__ import annotations

import json
import uuid
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.types import String, Uuid

from src.app.domain.machine_jobs.errors import ConcurrentDispatchError
from src.app.domain.machine_jobs.job import (
    LEASE,
    MACHINE_REVOKED,
    NOT_COMING_BACK,
    REBOOT_WAIT,
    RESULT_RETENTION,
    STEPS_SCHEMA,
    STOPPED_REPORTING,
    SUPERSEDED,
    Candidate,
    ClaimedJob,
    FinishedInspection,
    Job,
    JobKind,
    JobRepository,
    JobState,
    Outcome,
    Reaped,
    StepResult,
    StepStatus,
)
from src.app.domain.workspaces.value_objects import WorkspaceId

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence
    from datetime import datetime, timedelta

    from sqlalchemy.engine import RowMapping
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.domain.fleet.machine import Selector
    from src.app.domain.machine_jobs.job import Accepted, Finish, JobQuery, NewJob

REAP_BATCH: Final = 500

_IDS = bindparam("ids", type_=ARRAY(Uuid(as_uuid=True)))

_SUCCESSOR: Final = (
    "EXISTS (SELECT 1 FROM jobs s WHERE s.machine_id = jobs.machine_id "
    "AND s.playbook_id = jobs.playbook_id AND s.kind = jobs.kind AND s.state = 'queued')"
)

_SELECT: Final = (
    "SELECT j.*, m.name AS machine_name, v.version_number, u.username, "
    "o.name AS operator_name, "
    "c.compiler_version, (SELECT count(*) FROM playbook_version_steps s "
    "WHERE s.version_id = j.version_id) AS step_count FROM jobs j "
    "JOIN machines m ON m.id = j.machine_id "
    "LEFT JOIN playbook_versions v ON v.id = j.version_id "
    "LEFT JOIN users u ON u.id = j.requested_by_user_id "
    "LEFT JOIN operators o ON o.id = j.requested_by_operator_id "
    "LEFT JOIN compiled_scripts c ON c.version_id = j.version_id "
)


def _inspection_of(job: NewJob) -> str | None:
    if job.kind is not JobKind.INSPECT:
        return None
    named = json.loads(job.params).get("inspection")
    return named if isinstance(named, str) else None


def _steps_document(steps: Sequence[StepResult]) -> dict[str, Any]:
    return {
        "schema": STEPS_SCHEMA,
        "items": [
            {"index": step.index, "status": step.status.value, "seconds": step.seconds}
            for step in steps
        ],
    }


def _steps_of(document: dict[str, Any] | None) -> tuple[StepResult, ...] | None:
    if document is None:
        return None
    return tuple(
        StepResult(int(item["index"]), StepStatus(item["status"]), int(item["seconds"]))
        for item in document.get("items", [])
    )


def _job(row: RowMapping) -> Job:
    return Job(
        id=row["id"],
        workspace_id=WorkspaceId(row["workspace_id"]),
        dispatch_id=row["dispatch_id"],
        machine_id=row["machine_id"],
        machine_name=row["machine_name"],
        playbook_id=row["playbook_id"],
        version_id=row["version_id"],
        version_number=row["version_number"],
        kind=JobKind(row["kind"]),
        state=JobState(row["state"]),
        outcome=None if row["outcome"] is None else Outcome(row["outcome"]),
        error=row["error"],
        attempt=row["attempt"],
        exit_code=row["exit_code"],
        created_at=row["created_at"],
        expires_at=row["expires_at"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        requested_by_user_id=row["requested_by_user_id"],
        requested_by_username=row["username"],
        steps=_steps_of(row["steps"]),
        steps_rejected=row["steps_rejected"],
        compiler_version=row["compiler_version"],
        step_count=row["step_count"],
        log_hash=row["log_hash"],
        requested_by_operator_id=row["requested_by_operator_id"],
        requested_by_operator_name=row["operator_name"],
        change_request_id=row["change_request_id"],
        lease_token=row["lease_token"],
        signature=row["signature"],
        params=row["params"],
        result_hash=row["result_hash"],
    )


class SqlAlchemyJobRepository(JobRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def latest_inspections(
        self, workspace_id: WorkspaceId, inspection: str
    ) -> list[FinishedInspection]:
        rows = (
            await self._session.execute(
                text(
                    "SELECT DISTINCT ON (machine_id) machine_id, result_hash, finished_at "
                    "FROM jobs WHERE workspace_id = :workspace AND kind = 'inspect' "
                    "AND state = 'finished' AND outcome = 'ok' AND result_hash IS NOT NULL "
                    "AND (params::jsonb)->>'inspection' = :inspection "
                    "AND finished_at > now() - :retention "
                    "ORDER BY machine_id, finished_at DESC"
                ),
                {
                    "workspace": workspace_id.value,
                    "inspection": inspection,
                    "retention": RESULT_RETENTION,
                },
            )
        ).mappings()
        return [
            FinishedInspection(row["machine_id"], row["result_hash"], row["finished_at"])
            for row in rows
        ]

    async def candidates(
        self,
        workspace_id: WorkspaceId,
        *,
        selector: Selector | None,
        machine_ids: frozenset[uuid.UUID] | None,
    ) -> list[Candidate]:
        base = (
            "SELECT id, name, revoked_at IS NOT NULL AS revoked, token_id, labels, "
            "jobs_polled_at IS NOT NULL AS polled, agent_capabilities FROM machines "
            "WHERE workspace_id = :workspace "
        )
        if machine_ids is not None:
            statement = text(base + "AND id = ANY(:ids) ORDER BY name").bindparams(_IDS)
            parameters: dict[str, Any] = {"workspace": workspace_id.value, "ids": list(machine_ids)}
        else:
            statement = text(
                base + "AND revoked_at IS NULL AND labels @> :labels ORDER BY name"
            ).bindparams(bindparam("labels", type_=JSONB))
            pairs = {} if selector is None else selector.pairs
            parameters = {"workspace": workspace_id.value, "labels": pairs}
        rows = (await self._session.execute(statement, parameters)).mappings()
        return [
            Candidate(
                row["id"],
                row["name"],
                row["revoked"],
                row["token_id"],
                row["polled"],
                dict(row["labels"]),
                tuple(row["agent_capabilities"]),
            )
            for row in rows
        ]

    async def dispatch(self, jobs: Sequence[NewJob]) -> list[uuid.UUID]:
        if not jobs:
            return []
        first = jobs[0]
        replaced = await self._session.execute(
            text(
                "UPDATE jobs SET state = 'cancelled', error = :error, finished_at = now() "
                "WHERE state = 'queued' AND playbook_id IS NOT DISTINCT FROM :playbook "
                "AND kind = :kind AND machine_id = ANY(:ids) "
                "AND (kind <> 'inspect' OR (params::jsonb)->>'inspection' "
                "= CAST(:inspection AS text)) RETURNING id"
            ).bindparams(_IDS),
            {
                "error": SUPERSEDED,
                "playbook": first.playbook_id,
                "kind": first.kind.value,
                "ids": [job.machine_id for job in jobs],
                "inspection": _inspection_of(first),
            },
        )
        cancelled = [row[0] for row in replaced]
        try:
            async with self._session.begin_nested():
                await self._insert(jobs)
        except IntegrityError as conflict:
            raise ConcurrentDispatchError from conflict
        return cancelled

    async def _insert(self, jobs: Sequence[NewJob]) -> None:
        await self._session.execute(
            text(
                "INSERT INTO jobs (id, workspace_id, machine_id, playbook_id, version_id, "
                "dispatch_id, requested_by_user_id, requested_by_operator_id, "
                "change_request_id, kind, state, created_at, expires_at, signature, params) "
                "VALUES (:id, :workspace, :machine, :playbook, :version, :dispatch, :user, "
                ":operator, :change_request, :kind, 'queued', now(), :expires_at, :signature, "
                ":params)"
            ),
            [
                {
                    "id": job.id,
                    "workspace": job.workspace_id.value,
                    "machine": job.machine_id,
                    "playbook": job.playbook_id,
                    "version": job.version_id,
                    "dispatch": job.dispatch_id,
                    "user": job.requested_by_user_id,
                    "operator": job.requested_by_operator_id,
                    "change_request": job.change_request_id,
                    "kind": job.kind.value,
                    "expires_at": job.expires_at,
                    "signature": job.signature,
                    "params": job.params,
                }
                for job in jobs
            ],
        )

    async def queued_on(
        self, machine_ids: Sequence[uuid.UUID], playbook_id: uuid.UUID, kind: JobKind
    ) -> set[uuid.UUID]:
        rows = await self._session.execute(
            text(
                "SELECT machine_id FROM jobs WHERE state = 'queued' AND playbook_id = :playbook "
                "AND kind = :kind AND machine_id = ANY(:ids)"
            ).bindparams(_IDS),
            {"playbook": playbook_id, "kind": kind.value, "ids": list(machine_ids)},
        )
        return {row[0] for row in rows}

    async def now(self) -> datetime:
        stamp: datetime = (await self._session.execute(text("SELECT now()"))).scalar_one()
        return stamp

    async def many(self, job_ids: Sequence[uuid.UUID]) -> list[Job]:
        if not job_ids:
            return []
        rows = (
            await self._session.execute(
                text(_SELECT + "WHERE j.id = ANY(:ids) ORDER BY j.id").bindparams(_IDS),
                {"ids": list(job_ids)},
            )
        ).mappings()
        return [_job(row) for row in rows]

    async def sign(self, job_id: uuid.UUID, signature: str) -> bool:
        row = (
            await self._session.execute(
                text(
                    "UPDATE jobs SET signature = :signature WHERE id = :id AND state = 'queued' "
                    "AND signature IS NULL RETURNING id"
                ),
                {"id": job_id, "signature": signature},
            )
        ).first()
        return row is not None

    async def claim(
        self, machine_id: uuid.UUID, capabilities: Collection[str]
    ) -> ClaimedJob | None:
        lease = uuid.uuid4()
        kinds = [JobKind.APPLY.value, JobKind.CHECK.value]
        kinds += [kind.value for kind in (JobKind.INSPECT, JobKind.REBOOT) if kind in capabilities]
        try:
            async with self._session.begin_nested():
                row = (
                    await self._session.execute(
                        text(
                            "UPDATE jobs SET state = 'running', attempt = attempt + 1, "
                            "lease_token = :lease, lease_until = now() + :lease_for, "
                            "started_at = now(), steps = NULL, exit_code = NULL, error = NULL, "
                            "log_hash = NULL, result_hash = NULL, steps_rejected = 0, "
                            "claim_boot_id = (SELECT boot_id FROM machines WHERE id = :machine) "
                            "WHERE id = (SELECT id FROM jobs WHERE machine_id = :machine "
                            "AND state = 'queued' AND expires_at > now() "
                            "AND signature IS NOT NULL AND kind = ANY(:kinds) "
                            "AND NOT EXISTS (SELECT 1 FROM jobs r WHERE r.machine_id = :machine "
                            "AND r.state IN ('running', 'awaiting_reboot')) "
                            "ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED) "
                            "AND state = 'queued' "
                            "RETURNING id, kind, version_id, playbook_id, signature, params"
                        ).bindparams(bindparam("kinds", type_=ARRAY(String))),
                        {
                            "lease": lease,
                            "lease_for": LEASE,
                            "machine": machine_id,
                            "kinds": kinds,
                        },
                    )
                ).first()
        except IntegrityError:
            return None
        if row is None:
            return None
        return ClaimedJob(row[0], JobKind(row[1]), row[2], row[3], lease, row[4], row[5])

    async def stamp_polled(self, machine_id: uuid.UUID, older_than: timedelta) -> None:
        await self._session.execute(
            text(
                "UPDATE machines SET jobs_polled_at = now() WHERE id = :machine "
                "AND (jobs_polled_at IS NULL OR jobs_polled_at < now() - :older)"
            ),
            {"machine": machine_id, "older": older_than},
        )

    async def get(self, job_id: uuid.UUID) -> Job | None:
        row = (
            (await self._session.execute(text(_SELECT + "WHERE j.id = :id"), {"id": job_id}))
            .mappings()
            .first()
        )
        return None if row is None else _job(row)

    async def page(self, query: JobQuery) -> tuple[list[Job], int]:
        conditions = ["j.workspace_id = :workspace"]
        parameters: dict[str, Any] = {"workspace": query.workspace_id.value}
        for column, value in (
            ("playbook_id", query.playbook_id),
            ("machine_id", query.machine_id),
            ("dispatch_id", query.dispatch_id),
        ):
            if value is not None:
                conditions.append(f"j.{column} = :{column}")
                parameters[column] = value
        if query.kind is not None:
            conditions.append("j.kind = :kind")
            parameters["kind"] = query.kind.value
        if query.versioned_only:
            conditions.append("j.version_id IS NOT NULL")
        if query.playbook_ids is not None:
            conditions.append("j.playbook_id = ANY(:playbook_ids)")
            parameters["playbook_ids"] = list(query.playbook_ids)
        if query.within_labels is not None:
            conditions.append(
                "EXISTS (SELECT 1 FROM machines s WHERE s.id = j.machine_id "
                "AND s.labels @> CAST(:labels AS jsonb))"
            )
            parameters["labels"] = json.dumps(dict(query.within_labels))
        where = "WHERE " + " AND ".join(conditions) + " "
        total = await self._session.scalar(text("SELECT count(*) FROM jobs j " + where), parameters)
        rows = (
            await self._session.execute(
                text(
                    _SELECT + where + "ORDER BY j.created_at DESC, j.id LIMIT :limit OFFSET :offset"
                ),
                {**parameters, "limit": query.limit, "offset": query.offset},
            )
        ).mappings()
        return [_job(row) for row in rows], int(total or 0)

    async def record_steps(self, job_id: uuid.UUID, lease: uuid.UUID, steps: Accepted) -> bool:
        row = (
            await self._session.execute(
                text(
                    "UPDATE jobs SET steps = :steps, steps_rejected = steps_rejected + :rejected, "
                    "lease_until = now() + :lease_for "
                    "WHERE id = :id AND state = 'running' AND lease_token = :lease RETURNING id"
                ).bindparams(bindparam("steps", type_=JSONB)),
                {
                    "steps": _steps_document(steps.steps),
                    "rejected": steps.rejected,
                    "lease_for": LEASE,
                    "id": job_id,
                    "lease": lease,
                },
            )
        ).first()
        return row is not None

    async def finish(self, job_id: uuid.UUID, lease: uuid.UUID, finish: Finish) -> bool:
        row = (
            await self._session.execute(
                text(
                    "UPDATE jobs SET state = 'finished', outcome = :outcome, "
                    "exit_code = :exit_code, error = :error, steps = :steps, "
                    "steps_rejected = steps_rejected + :rejected, log_hash = :log_hash, "
                    "result_hash = :result_hash, finished_at = now(), lease_token = NULL, "
                    "lease_until = NULL "
                    "WHERE id = :id AND state = 'running' AND lease_token = :lease RETURNING id"
                ).bindparams(bindparam("steps", type_=JSONB)),
                {
                    "outcome": finish.outcome.value,
                    "exit_code": finish.exit_code,
                    "error": finish.error,
                    "steps": _steps_document(finish.steps.steps),
                    "rejected": finish.steps.rejected,
                    "log_hash": finish.log_hash,
                    "result_hash": finish.result_hash,
                    "id": job_id,
                    "lease": lease,
                },
            )
        ).first()
        return row is not None

    async def await_reboot(
        self, job_id: uuid.UUID, lease: uuid.UUID, exit_code: int, log_hash: str | None
    ) -> bool:
        row = (
            await self._session.execute(
                text(
                    "UPDATE jobs SET state = 'awaiting_reboot', exit_code = :exit_code, "
                    "log_hash = :log_hash, lease_token = NULL, lease_until = now() + :wait "
                    "WHERE id = :id AND state = 'running' AND lease_token = :lease "
                    "AND kind = 'reboot' RETURNING id"
                ),
                {
                    "exit_code": exit_code,
                    "log_hash": log_hash,
                    "wait": REBOOT_WAIT,
                    "id": job_id,
                    "lease": lease,
                },
            )
        ).first()
        return row is not None

    async def cancel(self, job_id: uuid.UUID, error: str | None) -> bool:
        row = (
            await self._session.execute(
                text(
                    "UPDATE jobs SET state = 'cancelled', error = :error, finished_at = now() "
                    "WHERE id = :id AND state = 'queued' RETURNING id"
                ),
                {"id": job_id, "error": error},
            )
        ).first()
        return row is not None

    async def close_for_machines(self, machine_ids: Sequence[uuid.UUID]) -> list[uuid.UUID]:
        if not machine_ids:
            return []
        parameters = {"ids": list(machine_ids), "error": MACHINE_REVOKED}
        cancelled = await self._session.execute(
            text(
                "UPDATE jobs SET state = 'cancelled', error = :error, finished_at = now() "
                "WHERE machine_id = ANY(:ids) AND state = 'queued' RETURNING id"
            ).bindparams(_IDS),
            parameters,
        )
        ids = [row[0] for row in cancelled]
        await self._session.execute(
            text(
                "UPDATE jobs SET state = 'finished', outcome = 'failed', error = :error, "
                "finished_at = now(), lease_token = NULL, lease_until = NULL "
                "WHERE machine_id = ANY(:ids) AND state IN ('running', 'awaiting_reboot')"
            ).bindparams(_IDS),
            parameters,
        )
        return ids

    async def cancel_operator_jobs(
        self,
        *,
        workspace_id: WorkspaceId | None = None,
        operator_id: uuid.UUID | None = None,
        error: str,
    ) -> list[uuid.UUID]:
        value: uuid.UUID | None
        if operator_id is not None:
            condition, value = "requested_by_operator_id = :value", operator_id
        else:
            condition = "workspace_id = :value AND requested_by_operator_id IS NOT NULL"
            value = None if workspace_id is None else workspace_id.value
        rows = await self._session.execute(
            text(
                "UPDATE jobs SET state = 'cancelled', error = :error, finished_at = now() "
                f"WHERE id IN (SELECT id FROM jobs WHERE {condition} AND state = 'queued' "
                "ORDER BY id FOR UPDATE) RETURNING id"
            ),
            {"value": value, "error": error},
        )
        return [row[0] for row in rows]

    async def count_operator_checks(self, operator_id: uuid.UUID) -> int:
        return int(
            await self._session.scalar(
                text(
                    "SELECT count(*) FROM jobs WHERE requested_by_operator_id = :operator "
                    "AND kind = 'check' AND created_at > now() - interval '1 day'"
                ),
                {"operator": operator_id},
            )
            or 0
        )

    async def machines_of_token(self, token_id: int) -> list[uuid.UUID]:
        rows = await self._session.execute(
            text("SELECT id FROM machines WHERE token_id = :token"), {"token": token_id}
        )
        return [row[0] for row in rows]

    async def reap(self) -> Reaped:
        expired = await self._session.execute(
            text(
                "UPDATE jobs SET state = 'expired', finished_at = now() "
                "WHERE state = 'queued' AND expires_at < now() RETURNING id"
            )
        )
        expired_count = len(expired.all())
        lapsed = await self._session.execute(
            text(
                "SELECT id FROM jobs WHERE state = 'running' AND lease_until < now() "
                "ORDER BY lease_until LIMIT :limit"
            ),
            {"limit": REAP_BATCH},
        )
        requeued: list[uuid.UUID] = []
        failed = 0
        for (job_id,) in lapsed.all():
            requeued_on, closed = await self._settle_lapsed(job_id)
            if requeued_on is not None:
                requeued.append(requeued_on)
            failed += closed
        rebooted, gave_up = await self._settle_reboots()
        await self._session.execute(
            text(
                "UPDATE jobs SET result_hash = NULL WHERE result_hash IS NOT NULL "
                "AND finished_at < now() - :retention"
            ),
            {"retention": RESULT_RETENTION},
        )
        return Reaped(
            expired=expired_count,
            requeued=tuple(requeued),
            failed=failed + gave_up,
            rebooted=rebooted,
        )

    async def _settle_reboots(self) -> tuple[int, int]:
        came_back = await self._session.execute(
            text(
                "UPDATE jobs SET state = 'finished', outcome = 'ok', finished_at = now(), "
                "lease_until = NULL WHERE state = 'awaiting_reboot' "
                "AND claim_boot_id IS NOT NULL AND EXISTS (SELECT 1 FROM machines m "
                "WHERE m.id = jobs.machine_id AND m.boot_id IS NOT NULL "
                "AND m.boot_id <> jobs.claim_boot_id) RETURNING id"
            )
        )
        gave_up = await self._session.execute(
            text(
                "UPDATE jobs SET state = 'finished', outcome = 'failed', error = :error, "
                "finished_at = now(), lease_until = NULL "
                "WHERE state = 'awaiting_reboot' AND lease_until < now() RETURNING id"
            ),
            {"error": NOT_COMING_BACK},
        )
        return len(came_back.all()), len(gave_up.all())

    async def _settle_lapsed(self, job_id: uuid.UUID) -> tuple[uuid.UUID | None, int]:
        try:
            async with self._session.begin_nested():
                requeued = (
                    await self._session.execute(
                        text(
                            "UPDATE jobs SET state = 'queued', lease_token = NULL, "
                            "lease_until = NULL WHERE id = :id AND state = 'running' "
                            "AND lease_until < now() AND attempt = 1 AND expires_at > now() "
                            f"AND NOT {_SUCCESSOR} RETURNING machine_id"
                        ),
                        {"id": job_id},
                    )
                ).first()
                if requeued is not None:
                    return requeued[0], 0
                closed = (
                    await self._session.execute(
                        text(
                            "UPDATE jobs SET state = 'finished', outcome = 'failed', "
                            f"error = CASE WHEN {_SUCCESSOR} THEN :superseded "
                            "ELSE :stopped END, finished_at = now(), lease_token = NULL, "
                            "lease_until = NULL WHERE id = :id AND state = 'running' "
                            "AND lease_until < now() RETURNING id"
                        ),
                        {"id": job_id, "superseded": SUPERSEDED, "stopped": STOPPED_REPORTING},
                    )
                ).first()
        except IntegrityError:
            return None, 0
        return None, 0 if closed is None else 1

    async def delete_before(self, cutoff: datetime, limit: int) -> int:
        deleted = await self._session.execute(
            text(
                "DELETE FROM jobs WHERE id IN (SELECT id FROM jobs WHERE created_at < :cutoff "
                "AND state IN ('finished', 'cancelled', 'expired') LIMIT :limit) RETURNING id"
            ),
            {"cutoff": cutoff, "limit": limit},
        )
        return len(deleted.all())
