from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from psycopg.types.json import Jsonb

if TYPE_CHECKING:
    from datetime import datetime

    from psycopg_pool import AsyncConnectionPool

MAX_ATTEMPTS: Final = 3
RETENTION_LOCK: Final = 7_341_950_001
CLAIM_LOCK: Final = 7_341_950_002
FAILED: Final = "failed"
TERMINAL: Final = frozenset({"done", "paused", "stopped", "error"})


class LeaseLostError(Exception):
    pass


class ChatGoneError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Lease:
    wakeup_id: uuid.UUID
    token: uuid.UUID
    session_id: uuid.UUID
    workspace_id: uuid.UUID
    user_id: int
    message_seq: int | None = None
    first_message_seq: int | None = None


@dataclass(frozen=True, slots=True)
class ChatRow:
    id: uuid.UUID
    workspace_id: uuid.UUID
    user_id: int
    operator_id: uuid.UUID
    state: str
    stop_requested: bool
    deleted: bool
    last_seq: int


@dataclass(frozen=True, slots=True)
class Reaped:
    requeued: int
    done: int
    dead: int
    failed_chats: tuple[uuid.UUID, ...] = ()


class Store:
    def __init__(self, pool: AsyncConnectionPool[Any]) -> None:
        self._pool = pool

    async def claim(self, per_person: int, lease_seconds: int) -> Lease | None:
        token = uuid.uuid4()
        async with self._pool.connection() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(%s)", (CLAIM_LOCK,))
            cursor = await connection.execute(
                "WITH candidate AS ("
                " SELECT w.id FROM assistant.wakeups w"
                " WHERE w.state = 'queued' AND w.run_at <= now()"
                " AND NOT EXISTS (SELECT 1 FROM assistant.wakeups r"
                "   WHERE r.session_id = w.session_id AND r.state = 'running')"
                " AND NOT EXISTS (SELECT 1 FROM assistant.wakeups q"
                "   WHERE q.session_id = w.session_id AND q.state = 'queued'"
                "   AND (q.message_seq IS NOT NULL, COALESCE(q.message_seq, 0), q.id)"
                "       < (w.message_seq IS NOT NULL, COALESCE(w.message_seq, 0), w.id))"
                " AND (SELECT count(*) FROM assistant.wakeups r"
                "   WHERE r.user_id = w.user_id AND r.state = 'running') < %s"
                " ORDER BY w.run_at, w.id LIMIT 1 FOR UPDATE SKIP LOCKED)"
                " UPDATE assistant.wakeups w SET state = 'running', lease_token = %s,"
                " lease_until = now() + make_interval(secs => %s), attempts = w.attempts + 1"
                " FROM candidate WHERE w.id = candidate.id"
                " RETURNING w.id, w.session_id, w.workspace_id, w.user_id, w.message_seq,"
                " w.first_message_seq",
                (per_person, token, lease_seconds),
            )
            row = await cursor.fetchone()
        if row is None:
            return None
        return Lease(
            row["id"],
            token,
            row["session_id"],
            row["workspace_id"],
            row["user_id"],
            row["message_seq"],
            row["first_message_seq"],
        )

    async def extend(self, lease: Lease, lease_seconds: int) -> bool:
        async with self._pool.connection() as connection:
            row = await (
                await connection.execute(
                    "UPDATE assistant.wakeups SET lease_until = now() + make_interval(secs => %s)"
                    " WHERE id = %s AND lease_token = %s AND state = 'running' RETURNING id",
                    (lease_seconds, lease.wakeup_id, lease.token),
                )
            ).fetchone()
        return row is not None

    async def reap(self) -> Reaped:
        requeued = done = dead = 0
        failed_chats: list[uuid.UUID] = []
        async with self._pool.connection() as connection:
            lapsed = await (
                await connection.execute(
                    "SELECT id, session_id, attempts, message_seq FROM assistant.wakeups"
                    " WHERE state = 'running' AND lease_until < now()"
                )
            ).fetchall()
            for row in lapsed:
                async with connection.transaction():
                    locked = await (
                        await connection.execute(
                            "SELECT 1 FROM assistant.wakeups WHERE id = %s AND state = 'running'"
                            " AND lease_until < now() FOR UPDATE SKIP LOCKED",
                            (row["id"],),
                        )
                    ).fetchone()
                    if locked is None:
                        continue
                    queued = await (
                        await connection.execute(
                            "SELECT 1 FROM assistant.wakeups"
                            " WHERE session_id = %s AND state = 'queued'",
                            (row["session_id"],),
                        )
                    ).fetchone()
                    if row["message_seq"] is None and queued is not None:
                        await self._set(connection, row["id"], "done")
                        done += 1
                    elif row["attempts"] >= MAX_ATTEMPTS:
                        await self._set(connection, row["id"], "dead")
                        paused = await (
                            await connection.execute(
                                "SELECT assistant.pause(%s, %s) AS paused",
                                (row["session_id"], FAILED),
                            )
                        ).fetchone()
                        if paused and paused["paused"]:
                            await self._insert_part(
                                connection,
                                row["session_id"],
                                None,
                                None,
                                "paused",
                                {"reason": FAILED},
                                row["message_seq"]
                                or await self._highest_person_seq(connection, row["session_id"]),
                            )
                            failed_chats.append(row["session_id"])
                        dead += 1
                    else:
                        await self._set(connection, row["id"], "queued")
                        requeued += 1
        return Reaped(requeued, done, dead, tuple(failed_chats))

    @staticmethod
    async def _set(connection: Any, wakeup_id: uuid.UUID, state: str) -> None:
        await connection.execute(
            "UPDATE assistant.wakeups SET state = %s, lease_token = NULL, lease_until = NULL,"
            " run_at = now() WHERE id = %s",
            (state, wakeup_id),
        )

    async def chat(self, session_id: uuid.UUID) -> ChatRow | None:
        async with self._pool.connection() as connection:
            row = await (
                await connection.execute(
                    "SELECT id, workspace_id, user_id, operator_id, state, last_seq,"
                    " stop_requested_at IS NOT NULL AS stop_requested,"
                    " deleted_at IS NOT NULL AS deleted"
                    " FROM assistant.sessions WHERE id = %s",
                    (session_id,),
                )
            ).fetchone()
        if row is None:
            return None
        return ChatRow(
            row["id"],
            row["workspace_id"],
            row["user_id"],
            row["operator_id"],
            row["state"],
            row["stop_requested"],
            row["deleted"],
            row["last_seq"],
        )

    async def sealed_key(self, workspace_id: uuid.UUID) -> tuple[uuid.UUID, bytes] | None:
        async with self._pool.connection() as connection:
            row = await (
                await connection.execute(
                    "SELECT operator_id, sealed FROM assistant.operator_keys"
                    " WHERE workspace_id = %s",
                    (workspace_id,),
                )
            ).fetchone()
        return None if row is None else (row["operator_id"], bytes(row["sealed"]))

    async def person_messages(
        self, session_id: uuid.UUID, after: int
    ) -> list[tuple[int, dict[str, Any]]]:
        async with self._pool.connection() as connection:
            rows = await (
                await connection.execute(
                    "SELECT seq, body FROM assistant.messages"
                    " WHERE session_id = %s AND role = 'person' AND seq > %s ORDER BY seq",
                    (session_id, after),
                )
            ).fetchall()
        return [(row["seq"], row["body"]) for row in rows]

    async def continue_paused(self, session_id: uuid.UUID) -> bool:
        async with self._pool.connection() as connection:
            row = await (
                await connection.execute(
                    "SELECT assistant.continue_paused(%s) AS resumed", (session_id,)
                )
            ).fetchone()
        return bool(row and row["resumed"])

    async def _guard(self, connection: Any, lease: Lease) -> None:
        row = await (
            await connection.execute(
                "SELECT 1 FROM assistant.wakeups WHERE id = %s AND lease_token = %s"
                " AND state = 'running' FOR UPDATE",
                (lease.wakeup_id, lease.token),
            )
        ).fetchone()
        if row is None:
            raise LeaseLostError

    async def _insert_part(
        self,
        connection: Any,
        session_id: uuid.UUID,
        turn_id: uuid.UUID | None,
        agent: str | None,
        kind: str,
        body: dict[str, Any],
        answers_seq: int | None,
    ) -> int:
        row = await (
            await connection.execute(
                "UPDATE assistant.sessions SET last_seq = last_seq + 1,"
                " last_activity_at = now() WHERE id = %s AND deleted_at IS NULL"
                " RETURNING last_seq, workspace_id",
                (session_id,),
            )
        ).fetchone()
        if row is None:
            raise ChatGoneError
        await connection.execute(
            "INSERT INTO assistant.messages"
            " (session_id, seq, workspace_id, turn_id, role, agent, kind, body, answers_seq)"
            " VALUES (%s, %s, %s, %s, 'assistant', %s, %s, %s, %s)",
            (
                session_id,
                row["last_seq"],
                row["workspace_id"],
                turn_id,
                agent,
                kind,
                Jsonb({"schema": 1, **body}),
                answers_seq,
            ),
        )
        return int(row["last_seq"])

    @staticmethod
    async def _highest_person_seq(connection: Any, session_id: uuid.UUID) -> int | None:
        row = await (
            await connection.execute(
                "SELECT max(seq) AS seq FROM assistant.messages"
                " WHERE session_id = %s AND role = 'person'",
                (session_id,),
            )
        ).fetchone()
        return None if row is None else row["seq"]

    async def newest_assistant_kind(self, session_id: uuid.UUID) -> str | None:
        async with self._pool.connection() as connection:
            row = await (
                await connection.execute(
                    "SELECT kind FROM assistant.messages"
                    " WHERE session_id = %s AND role = 'assistant' ORDER BY seq DESC LIMIT 1",
                    (session_id,),
                )
            ).fetchone()
        return None if row is None else row["kind"]

    async def highest_person_seq(self, session_id: uuid.UUID) -> int | None:
        async with self._pool.connection() as connection:
            return await self._highest_person_seq(connection, session_id)

    async def write_part(
        self,
        lease: Lease,
        turn_id: uuid.UUID,
        agent: str | None,
        kind: str,
        body: dict[str, Any],
        answers_seq: int | None = None,
    ) -> int:
        async with self._pool.connection() as connection, connection.transaction():
            await self._guard(connection, lease)
            return await self._insert_part(
                connection, lease.session_id, turn_id, agent, kind, body, answers_seq
            )

    async def pause(self, lease: Lease, reason: str) -> bool:
        async with self._pool.connection() as connection, connection.transaction():
            await self._guard(connection, lease)
            row = await (
                await connection.execute(
                    "SELECT assistant.pause(%s, %s) AS paused", (lease.session_id, reason)
                )
            ).fetchone()
        return bool(row and row["paused"])

    async def finish(self, lease: Lease, state: str = "done") -> None:
        async with self._pool.connection() as connection, connection.transaction():
            await self._guard(connection, lease)
            await self._set(connection, lease.wakeup_id, state)

    async def release(self, lease: Lease) -> None:
        async with self._pool.connection() as connection:
            await connection.execute(
                "UPDATE assistant.wakeups SET state = 'done', lease_token = NULL,"
                " lease_until = NULL WHERE id = %s AND lease_token = %s AND state = 'running'",
                (lease.wakeup_id, lease.token),
            )

    async def retire(self, older_than_days: int) -> list[uuid.UUID]:
        async with self._pool.connection() as connection, connection.transaction():
            locked = await (
                await connection.execute(
                    "SELECT pg_try_advisory_xact_lock(%s) AS locked", (RETENTION_LOCK,)
                )
            ).fetchone()
            if not (locked and locked["locked"]):
                return []
            await connection.execute("SELECT assistant.messages_maintain()")
            expired = await (
                await connection.execute(
                    "SELECT id FROM assistant.sessions WHERE deleted_at IS NOT NULL"
                    " OR last_activity_at < now() - make_interval(days => %s)",
                    (older_than_days,),
                )
            ).fetchall()
            ids = [row["id"] for row in expired]
            if ids:
                await connection.execute(
                    "DELETE FROM assistant.messages WHERE session_id = ANY(%s)", (ids,)
                )
                await connection.execute(
                    "DELETE FROM assistant.sessions WHERE id = ANY(%s)", (ids,)
                )
            await connection.execute(
                "DELETE FROM assistant.messages m WHERE NOT EXISTS"
                " (SELECT 1 FROM assistant.sessions s WHERE s.id = m.session_id)"
            )
            orphans = await (
                await connection.execute(
                    "SELECT DISTINCT thread_id FROM assistant.checkpoints c WHERE NOT EXISTS"
                    " (SELECT 1 FROM assistant.sessions s WHERE s.id::text = c.thread_id)"
                )
            ).fetchall()
        return ids + [uuid.UUID(row["thread_id"]) for row in orphans if _is_uuid(row["thread_id"])]

    async def activity_at(self, session_id: uuid.UUID) -> datetime | None:
        async with self._pool.connection() as connection:
            row = await (
                await connection.execute(
                    "SELECT last_activity_at FROM assistant.sessions WHERE id = %s", (session_id,)
                )
            ).fetchone()
        return None if row is None else row["last_activity_at"]


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True
