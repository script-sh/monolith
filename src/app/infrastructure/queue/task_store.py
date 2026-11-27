from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Final

from sqlalchemy import TextClause, text

from src.app.application.common.ports.task_queue import ClaimedTask, DeadTask, TaskStore

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import timedelta

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from src.app.application.common.ports.task_queue import LeasePolicy

MAX_ERROR: Final = 2000
LEASE_EXPIRED: Final = "lease expired"
REAP_BATCH: Final = 100

_CLAIM: Final = text(
    """
    UPDATE tasks SET state = 'running', attempts = attempts + 1,
           lease_until = now() + make_interval(secs => :lease), lease_token = :token
    WHERE id IN (
        SELECT id FROM tasks
        WHERE state = 'queued' AND run_at <= now() AND kind = :kind
        ORDER BY run_at
        LIMIT :limit
        FOR UPDATE SKIP LOCKED
    )
    RETURNING id, kind, payload, attempts
    """
)

_FAIR_CLAIM: Final = text(
    """
    WITH turns AS (
        SELECT id, run_at,
               row_number() OVER (PARTITION BY workspace_id ORDER BY run_at, id) AS turn
        FROM tasks
        WHERE state = 'queued' AND run_at <= now() AND kind = :kind
    ),
    picked AS (
        SELECT tasks.id FROM tasks JOIN turns ON turns.id = tasks.id
        ORDER BY turns.turn, turns.run_at, turns.id
        LIMIT :limit
        FOR UPDATE OF tasks SKIP LOCKED
    )
    UPDATE tasks SET state = 'running', attempts = attempts + 1,
           lease_until = now() + make_interval(secs => :lease), lease_token = :token
    WHERE id IN (SELECT id FROM picked) AND state = 'queued'
    RETURNING id, kind, payload, attempts
    """
)

_HELD: Final = "id = :id AND state = 'running' AND lease_token = :token"

_EXTEND: Final = text(
    f"UPDATE tasks SET lease_until = now() + make_interval(secs => :lease) WHERE {_HELD}"
)
_FINISH: Final = text(
    f"UPDATE tasks SET state = 'done', finished_at = now(), lease_until = NULL, "
    f"lease_token = NULL WHERE {_HELD}"
)
_REQUEUE: Final = text(
    f"UPDATE tasks SET state = 'queued', run_at = now() + make_interval(secs => :wait), "
    f"last_error = :error, lease_until = NULL, lease_token = NULL WHERE {_HELD}"
)
_BURY: Final = text(
    f"UPDATE tasks SET state = 'dead', finished_at = now(), last_error = :error, "
    f"lease_until = NULL, lease_token = NULL WHERE {_HELD}"
)
_RELEASE: Final = text(
    f"UPDATE tasks SET state = 'queued', attempts = attempts - 1, run_at = now(), "
    f"lease_until = NULL, lease_token = NULL WHERE {_HELD}"
)
_EXPIRED: Final = text(
    """
    SELECT id, kind, attempts, lease_token FROM tasks
    WHERE state = 'running' AND lease_until < now()
    ORDER BY lease_until
    LIMIT :limit
    FOR UPDATE SKIP LOCKED
    """
)
_PRUNE: Final = text(
    """
    DELETE FROM tasks
    WHERE (state = 'done' AND finished_at < now() - make_interval(secs => :done_for))
       OR (state = 'dead' AND finished_at < now() - make_interval(secs => :dead_for))
    """
)
_DEAD: Final = text(
    """
    SELECT id, kind, attempts, last_error, finished_at FROM tasks
    WHERE state = 'dead' ORDER BY finished_at DESC LIMIT :limit
    """
)
_RETRY: Final = text(
    """
    UPDATE tasks SET state = 'queued', attempts = 0, run_at = now(), finished_at = NULL
    WHERE id = :id AND state = 'dead'
    """
)


def _clip(error: str) -> str:
    return error[:MAX_ERROR]


class SqlAlchemyTaskStore(TaskStore):
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def claim(
        self, kind: str, limit: int, lease: timedelta, *, fair: bool = False
    ) -> Sequence[ClaimedTask]:
        if limit <= 0:
            return ()
        token = uuid.uuid4()
        async with self._session_factory() as session, session.begin():
            rows = await session.execute(
                _FAIR_CLAIM if fair else _CLAIM,
                {"kind": kind, "limit": limit, "lease": lease.total_seconds(), "token": token},
            )
            return tuple(
                ClaimedTask(
                    id=row.id,
                    kind=row.kind,
                    payload=row.payload,
                    attempts=row.attempts,
                    token=token,
                )
                for row in rows
            )

    async def extend(self, task: ClaimedTask, lease: timedelta) -> bool:
        return await self._held(_EXTEND, task, lease=lease.total_seconds())

    async def finish(self, task: ClaimedTask) -> bool:
        return await self._held(_FINISH, task)

    async def fail(self, task: ClaimedTask, error: str, retry_in: timedelta | None) -> bool:
        if retry_in is None:
            return await self._held(_BURY, task, error=_clip(error))
        return await self._held(_REQUEUE, task, error=_clip(error), wait=retry_in.total_seconds())

    async def release(self, task: ClaimedTask) -> bool:
        return await self._held(_RELEASE, task)

    async def reap(self, policy_of: dict[str, LeasePolicy], default: LeasePolicy) -> int:
        async with self._session_factory() as session, session.begin():
            expired = (await session.execute(_EXPIRED, {"limit": REAP_BATCH})).all()
            for row in expired:
                held = {"id": row.id, "token": row.lease_token}
                wait = policy_of.get(row.kind, default).wait_after(row.attempts)
                if wait is None:
                    await session.execute(_BURY, {**held, "error": LEASE_EXPIRED})
                else:
                    await session.execute(
                        _REQUEUE, {**held, "error": LEASE_EXPIRED, "wait": wait.total_seconds()}
                    )
            return len(expired)

    async def prune(self, done_for: timedelta, dead_for: timedelta) -> int:
        async with self._session_factory() as session, session.begin():
            result = await session.execute(
                _PRUNE,
                {"done_for": done_for.total_seconds(), "dead_for": dead_for.total_seconds()},
            )
            return int(getattr(result, "rowcount", 0) or 0)

    async def dead(self, limit: int) -> Sequence[DeadTask]:
        async with self._session_factory() as session:
            rows = await session.execute(_DEAD, {"limit": limit})
            return tuple(
                DeadTask(
                    id=row.id,
                    kind=row.kind,
                    attempts=row.attempts,
                    last_error=row.last_error,
                    finished_at=row.finished_at,
                )
                for row in rows
            )

    async def retry(self, task_id: uuid.UUID) -> bool:
        async with self._session_factory() as session, session.begin():
            result = await session.execute(_RETRY, {"id": task_id})
            return bool(getattr(result, "rowcount", 0))

    async def _held(self, statement: TextClause, task: ClaimedTask, **values: object) -> bool:
        async with self._session_factory() as session, session.begin():
            result = await session.execute(
                statement, {"id": task.id, "token": task.token, **values}
            )
            return bool(getattr(result, "rowcount", 0))
