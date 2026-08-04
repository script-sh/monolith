"""The single place every access decision goes through.

Today it only checks ownership, and only its own test exercises it - nothing owned exists
yet. That is the point: when playbook visibility, IP rules, tokens and tenancy arrive,
they change this function instead of ownership checks scattered across handlers.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from src.app.core.errors.base import ForbiddenError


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
