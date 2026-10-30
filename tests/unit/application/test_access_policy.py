"""The policy as a table (WORKSPACES_SPEC K6): every role against every permission, plus the two
ways of holding no role at all."""

from __future__ import annotations

import uuid

import pytest

from src.app.application.common.policies.access_policy import (
    Permission,
    Principal,
    PullContext,
    assert_can,
    can,
    can_pull,
)
from src.app.core.errors.base import ForbiddenError
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.value_objects import Role, WorkspaceId

HOME = WorkspaceId(uuid.uuid4())
TEAM = WorkspaceId(uuid.uuid4())

ALLOWED = {
    Role.VIEWER: {Permission.VIEW},
    Role.EDITOR: {Permission.VIEW, Permission.EDIT},
    Role.ADMIN: {Permission.VIEW, Permission.EDIT, Permission.MANAGE},
    Role.OWNER: set(Permission),
}


def _member(role: Role) -> Principal:
    return Principal(user_id=UserId(1), personal_workspace_id=HOME, roles={TEAM: role})


@pytest.mark.parametrize("role", list(Role))
@pytest.mark.parametrize("permission", list(Permission))
def test_each_role_holds_exactly_its_permissions(role: Role, permission: Permission) -> None:
    expected = permission in ALLOWED[role]
    assert can(_member(role), TEAM, permission) is expected
    if not expected:
        with pytest.raises(ForbiddenError):
            assert_can(_member(role), TEAM, permission)


@pytest.mark.parametrize("permission", list(Permission))
def test_a_role_elsewhere_grants_nothing_here(permission: Permission) -> None:
    """An owner of one workspace is a stranger to the next: roles are per workspace, never a
    rank the user carries around."""
    assert can(_member(Role.OWNER), WorkspaceId(uuid.uuid4()), permission) is False


def test_workspace_ids_are_compared_by_value() -> None:
    copy = WorkspaceId(uuid.UUID(str(TEAM.value)))
    assert can(_member(Role.VIEWER), copy, Permission.VIEW) is True


class _Public:
    is_public = True


class _Private:
    is_public = False


@pytest.mark.parametrize("role", list(Role))
def test_any_member_token_opens_a_private_playbook(role: Role) -> None:
    assert can_pull(PullContext(client_ip="203.0.113.9", token_role=role), _Private()) is True


def test_no_token_and_no_rule_keeps_a_private_playbook_closed() -> None:
    assert can_pull(PullContext(client_ip="203.0.113.9"), _Private()) is False
    assert can_pull(PullContext(client_ip="203.0.113.9"), _Public()) is True
