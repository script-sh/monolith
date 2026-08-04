from __future__ import annotations

from dataclasses import dataclass

import pytest

from src.app.application.common.policies.access_policy import assert_can_access, can_access
from src.app.core.errors.base import ForbiddenError


@dataclass(frozen=True)
class Viewer:
    actor_id: int


@dataclass(frozen=True)
class Playbook:
    owner_id: int


def test_the_owner_is_allowed() -> None:
    assert can_access(Viewer(actor_id=1), Playbook(owner_id=1)) is True
    assert_can_access(Viewer(actor_id=1), Playbook(owner_id=1))


def test_anyone_else_is_refused() -> None:
    assert can_access(Viewer(actor_id=2), Playbook(owner_id=1)) is False
    with pytest.raises(ForbiddenError):
        assert_can_access(Viewer(actor_id=2), Playbook(owner_id=1))


def test_ids_are_compared_by_value_not_identity() -> None:
    """Large ints are not interned, so an identity check would start failing past 256."""
    assert can_access(Viewer(actor_id=10**6), Playbook(owner_id=10**6)) is True
