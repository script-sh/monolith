"""The single place every access decision goes through.

Two questions live here, and deliberately not in a handler: may this actor touch this
resource, and may this request pull this playbook. When IP rules and tenancy arrive they
change these functions rather than checks scattered across routers - which is why
`assert_can_pull` already takes the request context it does not yet read.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from src.app.core.errors.base import ForbiddenError, NotFoundError


@runtime_checkable
class Actor(Protocol):
    @property
    def actor_id(self) -> int: ...


@runtime_checkable
class OwnedResource(Protocol):
    @property
    def owner_id(self) -> int: ...


def can_access(actor: Actor, resource: OwnedResource) -> bool:
    return actor.actor_id == resource.owner_id


def assert_can_access(actor: Actor, resource: OwnedResource) -> None:
    if not can_access(actor, resource):
        raise ForbiddenError("You do not have access to this resource.")


@runtime_checkable
class PullableResource(Protocol):
    @property
    def is_public(self) -> bool: ...


@dataclass(frozen=True, slots=True)
class PullContext:
    """What a pull knows about its caller. `client_ip` is unused today and present because
    the Phase 3 IP policy belongs *inside* `assert_can_pull`, not beside it - taking the
    parameter now is what keeps that from touching every call site later.
    """

    client_ip: str | None


def can_pull(context: PullContext, playbook: PullableResource) -> bool:
    return playbook.is_public


def assert_can_pull(context: PullContext, playbook: PullableResource) -> None:
    """Raises `NotFoundError`, never `ForbiddenError`: a private playbook must not be
    confirmed to exist to somebody who was not told about it. The owner API answers 403 for
    the same resource, because hiding it from a known actor buys nothing and would make
    "deleted" and "not yours" the same answer.
    """
    if not can_pull(context, playbook):
        raise NotFoundError("No such script.")
