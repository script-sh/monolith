"""Notification channels, the events that feed them and the delivery log
(`NOTIFICATIONS_SPEC.md`). Every endpoint here needs **manage**."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import urlsplit

from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.application.common.ports.event_bus import Signal
from src.app.core.errors.base import ConflictError, NotFoundError, ValidationError
from src.app.domain.users.value_objects.email import Email
from src.app.domain.workspaces.activity import Action, ActivityEntry, ActivityLog
from src.app.domain.workspaces.notifications import (
    MAX_CHANNELS,
    SUBSCRIBABLE,
    Channel,
    ChannelKind,
    NotificationEvent,
    is_public_address,
    new_webhook_secret,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.common.signals import CommitSignals
    from src.app.domain.users.value_objects.user_id import UserId
    from src.app.domain.workspaces.notifications import (
        DeliveryListing,
        NotificationRepository,
    )
    from src.app.domain.workspaces.repositories import WorkspaceRepository
    from src.app.domain.workspaces.value_objects import WorkspaceId

MAX_TARGET_LENGTH: Final = 500


class InvalidChannelError(ValidationError):
    code = "invalid_channel"


class ChannelLimitError(ConflictError):
    code = "channel_limit"

    def __init__(self) -> None:
        super().__init__(f"A workspace may have at most {MAX_CHANNELS} notification channels.")


class ChannelNotFoundError(NotFoundError):
    code = "channel_not_found"

    def __init__(self) -> None:
        super().__init__("No such notification channel.")


class Notifier:
    """Queues an event into the caller's transaction (N3); nothing is sent here."""

    def __init__(self, notifications: NotificationRepository, signals: CommitSignals) -> None:
        self._notifications = notifications
        self._signals = signals

    async def emit(
        self, workspace_id: WorkspaceId, event: NotificationEvent, data: dict[str, Any]
    ) -> None:
        await self._notifications.emit(workspace_id, event, data, datetime.now(UTC))
        self._signals.after_commit(Signal.NOTIFICATIONS)


_ACTION_EVENTS: Final = {
    Action.MEMBER_JOINED: NotificationEvent.MEMBER_JOINED,
    Action.MEMBER_REMOVED: NotificationEvent.MEMBER_REMOVED,
    Action.MEMBER_LEFT: NotificationEvent.MEMBER_REMOVED,
    Action.MACHINE_TOKEN_CREATED: NotificationEvent.MACHINE_TOKEN_CREATED,
}


class NotifyingActivityLog(ActivityLog):
    """The membership and token events of N2 are exactly entries the activity log already
    writes, in the same transaction; this queues their notification beside the entry rather
    than repeating the call at every place that logs one."""

    def __init__(self, inner: ActivityLog, notifier: Notifier) -> None:
        self._inner = inner
        self._notifier = notifier

    async def record(
        self,
        workspace_id: WorkspaceId,
        actor: UserId | None,
        action: Action,
        details: dict[str, Any],
        at: datetime,
    ) -> None:
        await self._inner.record(workspace_id, actor, action, details, at)
        event = _ACTION_EVENTS.get(action)
        if event is not None:
            await self._notifier.emit(
                workspace_id,
                event,
                {**details, "actor_id": None if actor is None else actor.value},
            )

    async def page(
        self, workspace_id: WorkspaceId, limit: int, offset: int
    ) -> tuple[list[ActivityEntry], int]:
        return await self._inner.page(workspace_id, limit, offset)

    async def delete_before(self, cutoff: datetime, limit: int) -> int:
        return await self._inner.delete_before(cutoff, limit)


@dataclass(frozen=True, slots=True)
class ChannelDTO:
    id: int
    kind: str
    target: str
    events: list[str]
    created_by: str | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class CreatedChannelDTO:
    channel: ChannelDTO
    secret: str | None


def _dto(channel: Channel, created_by: str | None) -> ChannelDTO:
    assert channel.id is not None and channel.created_at is not None
    return ChannelDTO(
        id=channel.id,
        kind=channel.kind.value,
        target=channel.target,
        events=sorted(event.value for event in channel.events),
        created_by=created_by,
        created_at=channel.created_at,
    )


def _webhook_target(raw: str, *, allow_private: bool) -> str:
    """Refuses at creation what delivery would refuse for certain; a name is checked again on
    every delivery, since what it resolves to can change (N7)."""
    target = raw.strip()
    parts = urlsplit(target)
    if parts.scheme != "https" and not (allow_private and parts.scheme == "http"):
        raise InvalidChannelError("A webhook URL must start with https://.")
    if not parts.hostname or parts.username or parts.password:
        raise InvalidChannelError("A webhook URL needs a host and no credentials.")
    try:
        ipaddress.ip_address(parts.hostname)
    except ValueError:
        return target
    if not allow_private and not is_public_address(parts.hostname):
        raise InvalidChannelError("A webhook cannot point at a private or local address.")
    return target


class ListChannels:
    def __init__(self, notifications: NotificationRepository) -> None:
        self._notifications = notifications

    async def execute(self, actor: Principal, workspace_id: WorkspaceId) -> list[ChannelDTO]:
        assert_can(actor, workspace_id, Permission.MANAGE)
        return [
            _dto(listing.channel, listing.created_by)
            for listing in await self._notifications.channels(workspace_id)
        ]


class CreateChannel:
    def __init__(
        self,
        notifications: NotificationRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        *,
        allow_private: bool,
    ) -> None:
        self._notifications = notifications
        self._workspaces = workspaces
        self._unit_of_work = unit_of_work
        self._activity = activity
        self._allow_private = allow_private

    async def execute(
        self,
        actor: Principal,
        workspace_id: WorkspaceId,
        *,
        kind: str,
        target: str,
        events: Sequence[str],
    ) -> CreatedChannelDTO:
        assert_can(actor, workspace_id, Permission.MANAGE)
        try:
            channel_kind = ChannelKind(kind)
            chosen = frozenset(NotificationEvent(event) for event in events)
        except ValueError as exc:
            raise InvalidChannelError("Unknown channel kind or event.") from exc
        if not chosen or not chosen <= SUBSCRIBABLE:
            raise InvalidChannelError("Choose at least one event to send.")
        if len(target) > MAX_TARGET_LENGTH:
            raise InvalidChannelError("The target is too long.")
        if channel_kind is ChannelKind.WEBHOOK:
            checked = _webhook_target(target, allow_private=self._allow_private)
            secret: str | None = new_webhook_secret()
        else:
            checked = await self._member_address(workspace_id, target)
            secret = None
        if len(await self._notifications.channels(workspace_id)) >= MAX_CHANNELS:
            raise ChannelLimitError

        now = datetime.now(UTC)
        stored = await self._notifications.add_channel(
            Channel(
                workspace_id=workspace_id,
                kind=channel_kind,
                target=checked,
                events=chosen,
                secret=secret,
                created_by=actor.user_id,
                created_at=now,
            )
        )
        await self._activity.record(
            workspace_id,
            actor.user_id,
            Action.CHANNEL_CREATED,
            {"kind": channel_kind.value, "target": checked},
            now,
        )
        await self._unit_of_work.commit()
        return CreatedChannelDTO(channel=_dto(stored, None), secret=secret)

    async def _member_address(self, workspace_id: WorkspaceId, raw: str) -> str:
        """N1: only a member's own address, so a channel cannot mail a stranger."""
        address = Email(raw).value
        if not await self._workspaces.has_member_with_email(workspace_id, address):
            raise InvalidChannelError("Email notifications go only to members of this workspace.")
        return address


class RemoveChannel:
    def __init__(
        self,
        notifications: NotificationRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> None:
        self._notifications = notifications
        self._unit_of_work = unit_of_work
        self._activity = activity

    async def execute(self, actor: Principal, workspace_id: WorkspaceId, channel_id: int) -> None:
        assert_can(actor, workspace_id, Permission.MANAGE)
        removed = await self._notifications.remove_channel(workspace_id, channel_id)
        if removed is None:
            raise ChannelNotFoundError
        await self._activity.record(
            workspace_id,
            actor.user_id,
            Action.CHANNEL_REMOVED,
            {"kind": removed.kind.value, "target": removed.target},
            datetime.now(UTC),
        )
        await self._unit_of_work.commit()


class TestChannel:
    """N9: a `test` event to this channel alone."""

    def __init__(self, notifications: NotificationRepository, unit_of_work: UnitOfWork) -> None:
        self._notifications = notifications
        self._unit_of_work = unit_of_work

    async def execute(self, actor: Principal, workspace_id: WorkspaceId, channel_id: int) -> None:
        assert_can(actor, workspace_id, Permission.MANAGE)
        queued = await self._notifications.emit(
            workspace_id,
            NotificationEvent.TEST,
            {"message": "A test notification from script.sh."},
            datetime.now(UTC),
            channel_id=channel_id,
        )
        if not queued:
            raise ChannelNotFoundError
        await self._unit_of_work.commit()


class ListDeliveries:
    def __init__(self, notifications: NotificationRepository) -> None:
        self._notifications = notifications

    async def execute(
        self, actor: Principal, workspace_id: WorkspaceId, limit: int
    ) -> list[DeliveryListing]:
        assert_can(actor, workspace_id, Permission.MANAGE)
        return await self._notifications.deliveries(workspace_id, limit)
