"""Where a workspace's notifications go, and how a delivery is signed (`NOTIFICATIONS_SPEC.md`)."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import secrets
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from datetime import datetime

    from src.app.domain.users.value_objects.user_id import UserId
    from src.app.domain.workspaces.value_objects import WorkspaceId

MAX_CHANNELS: Final = 10
MAX_DELIVERIES_LISTED: Final = 100
NOTIFICATION_RETENTION: Final = timedelta(days=30)
WEBHOOK_SECRET_PREFIX: Final = "whsec_"
# N4: the delay before each retry; one more failure than there are delays is final.
RETRY_DELAYS: Final = (
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=30),
    timedelta(hours=2),
    timedelta(hours=12),
)


class NotificationEvent(StrEnum):
    RUN_FAILED = "run.failed"
    RUN_DRIFT = "run.drift"
    VERSION_AWAITING_APPROVAL = "version.awaiting_approval"
    ANALYSIS_DANGER = "analysis.danger"
    MEMBER_JOINED = "member.joined"
    MEMBER_REMOVED = "member.removed"
    MACHINE_TOKEN_CREATED = "machine_token.created"
    CHANGE_REQUEST_OPENED = "change_request.opened"
    CHANGE_REQUEST_DECIDED = "change_request.decided"
    ALERT_FIRING = "alert.firing"
    ALERT_RESOLVED = "alert.resolved"
    TEST = "test"


SUBSCRIBABLE: Final = frozenset(NotificationEvent) - {NotificationEvent.TEST}


class ChannelKind(StrEnum):
    WEBHOOK = "webhook"
    EMAIL = "email"


class DeliveryStatus(StrEnum):
    PENDING = "pending"
    DELIVERED = "delivered"
    FAILED = "failed"


def new_webhook_secret() -> str:
    return WEBHOOK_SECRET_PREFIX + secrets.token_urlsafe(32)


def signature(secret: str, timestamp: int, body: bytes) -> str:
    """N5: the timestamp is inside the signed text, so a captured request cannot be replayed
    later under a fresh one."""
    digest = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    return f"sha256={digest.hexdigest()}"


def next_attempt(attempts: int, now: datetime) -> datetime | None:
    """After `attempts` failures, when to try again; None once the retries are spent."""
    if attempts > len(RETRY_DELAYS):
        return None
    return now + RETRY_DELAYS[attempts - 1]


_SHARED_ADDRESS_SPACE: Final = ipaddress.ip_network("100.64.0.0/10")


def is_public_address(raw: str) -> bool:
    """N7. Everything a cloud network or the host itself could answer on is refused: loopback,
    private, link-local (169.254.169.254 lives there), carrier-grade NAT, multicast, reserved."""
    try:
        address = ipaddress.ip_address(raw)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if address.version == 4 and address in _SHARED_ADDRESS_SPACE:
        return False
    return not (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    )


@dataclass(frozen=True, slots=True)
class Channel:
    workspace_id: WorkspaceId
    kind: ChannelKind
    target: str
    events: frozenset[NotificationEvent]
    secret: str | None = None
    created_by: UserId | None = None
    id: int | None = None
    created_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ChannelListing:
    channel: Channel
    created_by: str | None


@dataclass(frozen=True, slots=True)
class DueDelivery:
    id: int
    attempts: int
    event: NotificationEvent
    notification_id: int
    workspace_id: WorkspaceId
    payload: dict[str, Any]
    occurred_at: datetime
    kind: ChannelKind
    target: str
    secret: str | None


@dataclass(frozen=True, slots=True)
class DeliveryListing:
    id: int
    channel_id: int
    kind: ChannelKind
    target: str
    event: str
    status: DeliveryStatus
    attempts: int
    last_status: int | None
    last_error: str | None
    next_attempt_at: datetime | None
    delivered_at: datetime | None
    created_at: datetime


class NotificationRepository(ABC):
    @abstractmethod
    async def channels(self, workspace_id: WorkspaceId) -> list[ChannelListing]: ...

    @abstractmethod
    async def add_channel(self, channel: Channel) -> Channel: ...

    @abstractmethod
    async def remove_channel(
        self, workspace_id: WorkspaceId, channel_id: int
    ) -> Channel | None: ...

    @abstractmethod
    async def emit(
        self,
        workspace_id: WorkspaceId,
        event: NotificationEvent,
        payload: dict[str, Any],
        at: datetime,
        *,
        channel_id: int | None = None,
    ) -> int:
        """N3: one notification and a delivery per subscribed channel - or to `channel_id`
        alone, for a test - in the caller's transaction. Returns how many deliveries."""

    @abstractmethod
    async def claim_due(self, now: datetime, limit: int) -> list[DueDelivery]:
        """Locked with SKIP LOCKED until the caller commits (N4)."""

    @abstractmethod
    async def delivered(self, delivery_id: int, at: datetime, status: int | None) -> None: ...

    @abstractmethod
    async def attempt_failed(
        self,
        delivery_id: int,
        *,
        attempts: int,
        status: int | None,
        error: str,
        retry_at: datetime | None,
    ) -> None:
        """`retry_at` None marks it failed for good."""

    @abstractmethod
    async def deliveries(self, workspace_id: WorkspaceId, limit: int) -> list[DeliveryListing]: ...

    @abstractmethod
    async def delete_before(self, cutoff: datetime, limit: int) -> int: ...
