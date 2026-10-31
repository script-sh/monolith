"""The delivery job against a real Postgres, where the claim's lock is real
(`NOTIFICATIONS_SPEC.md` N4, N5)."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.app.application.common.ports.webhook_sender import WebhookResult, WebhookSender
from src.app.application.jobs.deliver_notifications import DeliverNotifications
from src.app.domain.workspaces.notifications import (
    RETRY_DELAYS,
    Channel,
    ChannelKind,
    NotificationEvent,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.notification_repository import (
    SqlAlchemyNotificationRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.unit_of_work import SqlAlchemyUnitOfWork
from tests._doubles import personal_workspace
from tests.integration._playbook_factory import insert_user
from tests.unit.application.conftest import RecordingEmailSender

if TYPE_CHECKING:
    from collections.abc import Mapping

    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.domain.workspaces.value_objects import WorkspaceId

pytestmark = pytest.mark.integration

NOW = datetime(2026, 10, 31, 12, 0, tzinfo=UTC)
SECRET = "whsec_test"


class Receiver(WebhookSender):
    def __init__(self, status: int) -> None:
        self.status = status
        self.received: list[tuple[str, bytes, dict[str, str]]] = []

    async def post(self, url: str, body: bytes, headers: Mapping[str, str]) -> WebhookResult:
        self.received.append((url, body, dict(headers)))
        return WebhookResult(self.status)


async def _workspace_with_webhook(session: AsyncSession) -> tuple[WorkspaceId, int]:
    owner = await insert_user(session, "notify@example.com", "notifyuser")
    workspace = personal_workspace(owner)
    channel = await SqlAlchemyNotificationRepository(session).add_channel(
        Channel(
            workspace_id=workspace,
            kind=ChannelKind.WEBHOOK,
            target="https://hooks.example.com/in",
            events=frozenset({NotificationEvent.RUN_FAILED}),
            secret=SECRET,
            created_at=NOW,
        )
    )
    assert channel.id is not None
    await session.commit()
    return workspace, channel.id


def job(session: AsyncSession, receiver: WebhookSender) -> DeliverNotifications:
    return DeliverNotifications(
        SqlAlchemyNotificationRepository(session),
        receiver,
        RecordingEmailSender(),  # type: ignore[arg-type]
        SqlAlchemyUnitOfWork(session),
    )


async def test_an_event_reaches_only_the_channels_that_subscribed(session: AsyncSession) -> None:
    workspace, _ = await _workspace_with_webhook(session)
    notifications = SqlAlchemyNotificationRepository(session)

    unheard = await notifications.emit(workspace, NotificationEvent.MEMBER_JOINED, {}, NOW)
    heard = await notifications.emit(workspace, NotificationEvent.RUN_FAILED, {"step": 2}, NOW)

    assert (unheard, heard) == (0, 1)


async def test_a_delivery_is_signed_so_the_receiver_can_check_it(session: AsyncSession) -> None:
    workspace, _ = await _workspace_with_webhook(session)
    await SqlAlchemyNotificationRepository(session).emit(
        workspace, NotificationEvent.RUN_FAILED, {"step": 2}, NOW
    )
    await session.commit()
    receiver = Receiver(204)

    report = await job(session, receiver).execute(NOW)

    assert report.delivered == 1
    _, body, headers = receiver.received[0]
    signed = f"{headers['X-ScriptSh-Timestamp']}.".encode() + body
    expected = hmac.new(SECRET.encode(), signed, hashlib.sha256).hexdigest()
    assert headers["X-ScriptSh-Signature"] == f"sha256={expected}"
    assert json.loads(body)["data"] == {"step": 2}
    assert headers["X-ScriptSh-Event"] == "run.failed"
    status = await session.scalar(text("SELECT status FROM notification_deliveries"))
    assert status == "delivered"


async def test_failures_back_off_and_the_last_one_is_final(session: AsyncSession) -> None:
    workspace, _ = await _workspace_with_webhook(session)
    await SqlAlchemyNotificationRepository(session).emit(
        workspace, NotificationEvent.RUN_FAILED, {}, NOW
    )
    await session.commit()
    down = Receiver(500)

    moment = NOW
    for delay in RETRY_DELAYS:
        await job(session, down).execute(moment)
        row = (
            await session.execute(
                text("SELECT status, attempts, next_attempt_at FROM notification_deliveries")
            )
        ).one()
        assert row[0] == "pending"
        assert row[2] - moment >= delay - timedelta(seconds=5)
        moment = row[2]
    await job(session, down).execute(moment)

    final = (
        await session.execute(
            text("SELECT status, attempts, last_status FROM notification_deliveries")
        )
    ).one()
    assert tuple(final) == ("failed", len(RETRY_DELAYS) + 1, 500)
    assert len(down.received) == len(RETRY_DELAYS) + 1


async def test_two_runs_at_once_never_send_one_delivery_twice(
    session: AsyncSession, migrated_url: str
) -> None:
    """N4: the second run skips what the first has locked instead of waiting for it."""
    workspace, _ = await _workspace_with_webhook(session)
    await SqlAlchemyNotificationRepository(session).emit(
        workspace, NotificationEvent.RUN_FAILED, {}, NOW
    )
    await session.commit()

    engine = create_async_engine(migrated_url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as first, factory() as second:
            claimed = await SqlAlchemyNotificationRepository(first).claim_due(NOW, 10)
            skipped = await SqlAlchemyNotificationRepository(second).claim_due(NOW, 10)
            await first.rollback()
            await second.rollback()
    finally:
        await engine.dispose()

    assert (len(claimed), len(skipped)) == (1, 0)
