"""Sends what the outbox holds (`NOTIFICATIONS_SPEC.md` N4, N5, N8)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from src.app.application.common.ports.email_sender import EmailDeliveryError
from src.app.core.logging.logger import get_logger
from src.app.domain.workspaces.notifications import (
    ChannelKind,
    DueDelivery,
    next_attempt,
    signature,
)

if TYPE_CHECKING:
    from src.app.application.common.ports.email_sender import EmailSender
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.common.ports.webhook_sender import WebhookSender
    from src.app.domain.workspaces.notifications import NotificationRepository

logger = get_logger(__name__)

BATCH: Final = 100


@dataclass(frozen=True, slots=True)
class DeliveryReport:
    delivered: int
    failed: int


def webhook_body(delivery: DueDelivery) -> bytes:
    return json.dumps(
        {
            "id": delivery.notification_id,
            "event": delivery.event.value,
            "workspace_id": str(delivery.workspace_id.value),
            "occurred_at": delivery.occurred_at.isoformat(),
            "data": delivery.payload,
        },
        separators=(",", ":"),
        sort_keys=True,
    ).encode()


def _email_text(delivery: DueDelivery) -> tuple[str, str]:
    lines = [f"{key}: {value}" for key, value in sorted(delivery.payload.items()) if value]
    subject = f"script.sh: {delivery.event.value}"
    return subject, "\n".join([f"Event: {delivery.event.value}", *lines, ""])


class DeliverNotifications:
    """Claims due rows with SKIP LOCKED and commits once the batch is settled, so two runs at
    once split the work instead of sending a delivery twice."""

    def __init__(
        self,
        notifications: NotificationRepository,
        webhooks: WebhookSender,
        email: EmailSender,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._notifications = notifications
        self._webhooks = webhooks
        self._email = email
        self._unit_of_work = unit_of_work

    async def execute(self, now: datetime | None = None) -> DeliveryReport:
        moment = now or datetime.now(UTC)
        claimed = await self._notifications.claim_due(moment, BATCH)
        delivered = failed = 0
        for delivery in claimed:
            status, error = await self._send(delivery)
            at = moment if now is not None else datetime.now(UTC)
            if error is None:
                await self._notifications.delivered(delivery.id, at, status)
                delivered += 1
                continue
            attempts = delivery.attempts + 1
            await self._notifications.attempt_failed(
                delivery.id,
                attempts=attempts,
                status=status,
                error=error,
                retry_at=next_attempt(attempts, at),
            )
            failed += 1
        await self._unit_of_work.commit()
        if claimed:
            logger.info("Notifications: %d delivered, %d failed", delivered, failed)
        return DeliveryReport(delivered=delivered, failed=failed)

    async def _send(self, delivery: DueDelivery) -> tuple[int | None, str | None]:
        if delivery.kind is ChannelKind.EMAIL:
            subject, text = _email_text(delivery)
            try:
                await self._email.send(to=delivery.target, subject=subject, body=text)
            except EmailDeliveryError as exc:
                return None, f"email: {exc}"
            return None, None

        body = webhook_body(delivery)
        timestamp = int(datetime.now(UTC).timestamp())
        result = await self._webhooks.post(
            delivery.target,
            body,
            {
                "Content-Type": "application/json",
                "User-Agent": "script.sh-webhooks",
                "X-ScriptSh-Event": delivery.event.value,
                "X-ScriptSh-Delivery": str(delivery.id),
                "X-ScriptSh-Timestamp": str(timestamp),
                "X-ScriptSh-Signature": signature(delivery.secret or "", timestamp, body),
            },
        )
        if result.delivered:
            return result.status, None
        return result.status, result.error or f"http {result.status}"
