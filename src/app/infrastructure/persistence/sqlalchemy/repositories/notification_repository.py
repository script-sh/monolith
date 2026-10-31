from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, select, update

from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.notifications import (
    MAX_DELIVERIES_LISTED,
    Channel,
    ChannelKind,
    ChannelListing,
    DeliveryListing,
    DeliveryStatus,
    DueDelivery,
    NotificationEvent,
    NotificationRepository,
)
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.infrastructure.persistence.sqlalchemy.models.notification_model import (
    NotificationChannelModel,
    NotificationDeliveryModel,
    NotificationModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.user_model import UserModel

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession


def _channel(model: NotificationChannelModel) -> Channel:
    return Channel(
        id=model.id,
        workspace_id=WorkspaceId(model.workspace_id),
        kind=ChannelKind(model.kind),
        target=model.target,
        events=frozenset(NotificationEvent(event) for event in model.events),
        secret=model.secret,
        created_by=None if model.created_by is None else UserId(model.created_by),
        created_at=model.created_at,
    )


class SqlAlchemyNotificationRepository(NotificationRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def channels(self, workspace_id: WorkspaceId) -> list[ChannelListing]:
        rows = await self._session.execute(
            select(NotificationChannelModel, UserModel.username)
            .outerjoin(UserModel, UserModel.id == NotificationChannelModel.created_by)
            .where(NotificationChannelModel.workspace_id == workspace_id.value)
            .order_by(NotificationChannelModel.created_at, NotificationChannelModel.id)
        )
        return [ChannelListing(_channel(model), username) for model, username in rows.tuples()]

    async def add_channel(self, channel: Channel) -> Channel:
        model = NotificationChannelModel(
            workspace_id=channel.workspace_id.value,
            kind=channel.kind.value,
            target=channel.target,
            secret=channel.secret,
            events=sorted(event.value for event in channel.events),
            created_by=None if channel.created_by is None else channel.created_by.value,
            created_at=channel.created_at,
        )
        self._session.add(model)
        await self._session.flush()
        return _channel(model)

    async def remove_channel(self, workspace_id: WorkspaceId, channel_id: int) -> Channel | None:
        removed = await self._session.scalars(
            delete(NotificationChannelModel)
            .where(
                NotificationChannelModel.id == channel_id,
                NotificationChannelModel.workspace_id == workspace_id.value,
            )
            .returning(NotificationChannelModel)
        )
        found = removed.one_or_none()
        return None if found is None else _channel(found)

    async def emit(
        self,
        workspace_id: WorkspaceId,
        event: NotificationEvent,
        payload: dict[str, Any],
        at: datetime,
        *,
        channel_id: int | None = None,
    ) -> int:
        query = select(NotificationChannelModel.id).where(
            NotificationChannelModel.workspace_id == workspace_id.value
        )
        if channel_id is None:
            query = query.where(NotificationChannelModel.events.contains([event.value]))
        else:
            query = query.where(NotificationChannelModel.id == channel_id)
        targets = list(await self._session.scalars(query))
        if not targets:
            return 0
        notification = NotificationModel(
            workspace_id=workspace_id.value, event=event.value, payload=payload, created_at=at
        )
        self._session.add(notification)
        await self._session.flush()
        self._session.add_all(
            NotificationDeliveryModel(
                notification_id=notification.id,
                channel_id=target,
                status=DeliveryStatus.PENDING.value,
                next_attempt_at=at,
            )
            for target in targets
        )
        await self._session.flush()
        return len(targets)

    async def claim_due(self, now: datetime, limit: int) -> list[DueDelivery]:
        due = (
            select(NotificationDeliveryModel.id)
            .where(
                NotificationDeliveryModel.status == DeliveryStatus.PENDING.value,
                NotificationDeliveryModel.next_attempt_at <= now,
            )
            .order_by(NotificationDeliveryModel.next_attempt_at, NotificationDeliveryModel.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        claimed = list(await self._session.scalars(due))
        if not claimed:
            return []
        rows = await self._session.execute(
            select(NotificationDeliveryModel, NotificationModel, NotificationChannelModel)
            .join(
                NotificationModel, NotificationModel.id == NotificationDeliveryModel.notification_id
            )
            .join(
                NotificationChannelModel,
                NotificationChannelModel.id == NotificationDeliveryModel.channel_id,
            )
            .where(NotificationDeliveryModel.id.in_(claimed))
            .order_by(NotificationDeliveryModel.id)
        )
        return [
            DueDelivery(
                id=delivery.id,
                attempts=delivery.attempts,
                event=NotificationEvent(notification.event),
                notification_id=notification.id,
                workspace_id=WorkspaceId(notification.workspace_id),
                payload=dict(notification.payload),
                occurred_at=notification.created_at,
                kind=ChannelKind(channel.kind),
                target=channel.target,
                secret=channel.secret,
            )
            for delivery, notification, channel in rows.tuples()
        ]

    async def delivered(self, delivery_id: int, at: datetime, status: int | None) -> None:
        await self._session.execute(
            update(NotificationDeliveryModel)
            .where(NotificationDeliveryModel.id == delivery_id)
            .values(
                status=DeliveryStatus.DELIVERED.value,
                attempts=NotificationDeliveryModel.attempts + 1,
                delivered_at=at,
                last_status=status,
                last_error=None,
                next_attempt_at=None,
            )
        )

    async def attempt_failed(
        self,
        delivery_id: int,
        *,
        attempts: int,
        status: int | None,
        error: str,
        retry_at: datetime | None,
    ) -> None:
        await self._session.execute(
            update(NotificationDeliveryModel)
            .where(NotificationDeliveryModel.id == delivery_id)
            .values(
                status=(
                    DeliveryStatus.PENDING if retry_at is not None else DeliveryStatus.FAILED
                ).value,
                attempts=attempts,
                last_status=status,
                last_error=error[:300],
                next_attempt_at=retry_at,
            )
        )

    async def deliveries(self, workspace_id: WorkspaceId, limit: int) -> list[DeliveryListing]:
        rows = await self._session.execute(
            select(NotificationDeliveryModel, NotificationModel, NotificationChannelModel)
            .join(
                NotificationModel, NotificationModel.id == NotificationDeliveryModel.notification_id
            )
            .join(
                NotificationChannelModel,
                NotificationChannelModel.id == NotificationDeliveryModel.channel_id,
            )
            .where(NotificationModel.workspace_id == workspace_id.value)
            .order_by(NotificationModel.created_at.desc(), NotificationDeliveryModel.id.desc())
            .limit(min(limit, MAX_DELIVERIES_LISTED))
        )
        return [
            DeliveryListing(
                id=delivery.id,
                channel_id=channel.id,
                kind=ChannelKind(channel.kind),
                target=channel.target,
                event=notification.event,
                status=DeliveryStatus(delivery.status),
                attempts=delivery.attempts,
                last_status=delivery.last_status,
                last_error=delivery.last_error,
                next_attempt_at=delivery.next_attempt_at,
                delivered_at=delivery.delivered_at,
                created_at=notification.created_at,
            )
            for delivery, notification, channel in rows.tuples()
        ]

    async def delete_before(self, cutoff: datetime, limit: int) -> int:
        doomed = (
            select(NotificationModel.id)
            .where(NotificationModel.created_at < cutoff)
            .order_by(NotificationModel.created_at)
            .limit(limit)
        )
        deleted = await self._session.execute(
            delete(NotificationModel)
            .where(NotificationModel.id.in_(doomed.scalar_subquery()))
            .returning(NotificationModel.id)
        )
        return len(deleted.scalars().all())
