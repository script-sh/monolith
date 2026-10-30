"""Who may change whom, and who may walk in through an invitation (WORKSPACES_SPEC K11-K18)."""

from __future__ import annotations

import re
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from src.app.application.workspaces.mailer import InvitationMailer
from src.app.application.workspaces.use_cases import (
    AcceptInvitation,
    ChangeRole,
    CreateOrganization,
    InviteMember,
    LoadPrincipal,
    RemoveMember,
    RenameWorkspace,
    RevokeInvitation,
)
from src.app.core.config.settings import EmailSettings
from src.app.core.errors.base import ForbiddenError, TooManyRequestsError
from src.app.domain.users.entities.user import User
from src.app.domain.users.value_objects.email import Email
from src.app.domain.users.value_objects.username import Username
from src.app.domain.workspaces.entities import Membership, Workspace
from src.app.domain.workspaces.errors import (
    InvitationMismatchError,
    InvitationNotFoundError,
    LastOwnerError,
    PersonalWorkspaceError,
)
from src.app.domain.workspaces.value_objects import Role, WorkspaceId
from tests._doubles import NoPolicy
from tests.unit.application.conftest import RecordingEmailSender
from tests.unit.application.fakes import FakeRateLimiter, FakeUnitOfWork, FakeUserRepository
from tests.unit.application.workspace_fakes import (
    FakeInvitationRepository,
    FakeWorkspaceRepository,
    RecordingActivityLog,
)

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import Principal
    from src.app.domain.users.value_objects.user_id import UserId

NOW = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)


class _World:
    def __init__(self) -> None:
        self.workspaces = FakeWorkspaceRepository()
        self.invitations = FakeInvitationRepository(self.workspaces)
        self.users = FakeUserRepository()
        self.limiter = FakeRateLimiter()
        self.sender = RecordingEmailSender()
        self.unit_of_work = FakeUnitOfWork()
        self.activity = RecordingActivityLog()

    async def user(self, handle: str, *, verified: bool = True) -> UserId:
        user = await self.users.add(
            User(
                email=Email(f"{handle}@example.com"),
                username=Username(handle),
                created_at=NOW,
                updated_at=NOW,
            )
        )
        assert user.id is not None
        if verified:
            user.verify_email(NOW)
        self.workspaces.emails[user.id] = str(user.email)
        personal = Workspace.personal(user.id, NOW)
        await self.workspaces.add(personal, Membership(personal.id, user.id, Role.OWNER, NOW))
        return user.id

    async def actor(self, user: UserId) -> Principal:
        return await LoadPrincipal(self.workspaces).execute(user)

    async def organization(self, owner: UserId) -> WorkspaceId:
        created = await CreateOrganization(self.workspaces, self.unit_of_work).execute(
            await self.actor(owner), "Acme"
        )
        return WorkspaceId(uuid.UUID(created.id))

    async def join(self, workspace: WorkspaceId, user: UserId, role: Role) -> None:
        await self.workspaces.add_member(Membership(workspace, user, role, NOW))

    def invite(self) -> InviteMember:
        return InviteMember(
            self.workspaces,
            self.invitations,
            self.users,
            self.limiter,
            InvitationMailer(self.sender, EmailSettings(_env_file=None)),  # type: ignore[arg-type]
            self.unit_of_work,
            self.activity,
        )

    def accept(self) -> AcceptInvitation:
        return AcceptInvitation(
            self.workspaces, self.invitations, self.users, self.unit_of_work, self.activity
        )

    def last_token(self) -> str:
        found = re.search(r"invite\?token=(\S+)", self.sender.sent[-1][1])
        assert found is not None
        return found.group(1)


@pytest.fixture
def world() -> _World:
    return _World()


async def test_the_last_owner_can_neither_step_down_nor_leave(world: _World) -> None:
    owner = await world.user("owner")
    team = await world.organization(owner)
    actor = await world.actor(owner)

    with pytest.raises(LastOwnerError):
        await ChangeRole(world.workspaces, world.unit_of_work, world.activity, NoPolicy()).execute(
            actor, team, owner, "admin"
        )
    with pytest.raises(LastOwnerError):
        await RemoveMember(
            world.workspaces, world.unit_of_work, world.activity, NoPolicy()
        ).execute(actor, team, owner)

    assert await world.workspaces.role_of(team, owner) is Role.OWNER


async def test_with_a_second_owner_the_first_may_step_down(world: _World) -> None:
    owner, heir = await world.user("owner"), await world.user("heir")
    team = await world.organization(owner)
    await world.join(team, heir, Role.ADMIN)
    change = ChangeRole(world.workspaces, world.unit_of_work, world.activity, NoPolicy())

    await change.execute(await world.actor(owner), team, heir, "owner")
    await change.execute(await world.actor(owner), team, owner, "viewer")

    assert await world.workspaces.role_of(team, owner) is Role.VIEWER
    assert await world.workspaces.role_of(team, heir) is Role.OWNER


@pytest.mark.parametrize(
    ("target_role", "new_role"),
    [
        (Role.EDITOR, Role.ADMIN),
        (Role.ADMIN, Role.VIEWER),
        (Role.OWNER, Role.VIEWER),
    ],
)
async def test_an_admin_acts_only_below_their_own_rank(
    world: _World, target_role: Role, new_role: Role
) -> None:
    owner, admin, other = (
        await world.user("owner"),
        await world.user("admin"),
        await world.user("other"),
    )
    team = await world.organization(owner)
    await world.join(team, admin, Role.ADMIN)
    if target_role is not Role.OWNER:
        await world.join(team, other, target_role)
    target = owner if target_role is Role.OWNER else other

    with pytest.raises(ForbiddenError):
        await ChangeRole(world.workspaces, world.unit_of_work, world.activity, NoPolicy()).execute(
            await world.actor(admin), team, target, new_role.value
        )
    assert await world.workspaces.role_of(team, target) is target_role


async def test_an_admin_manages_editors_and_viewers(world: _World) -> None:
    owner, admin, editor = (
        await world.user("owner"),
        await world.user("admin"),
        await world.user("editor"),
    )
    team = await world.organization(owner)
    await world.join(team, admin, Role.ADMIN)
    await world.join(team, editor, Role.EDITOR)

    await ChangeRole(world.workspaces, world.unit_of_work, world.activity, NoPolicy()).execute(
        await world.actor(admin), team, editor, "viewer"
    )
    await RemoveMember(world.workspaces, world.unit_of_work, world.activity, NoPolicy()).execute(
        await world.actor(admin), team, editor
    )

    assert await world.workspaces.role_of(team, editor) is None


async def test_nobody_raises_their_own_role(world: _World) -> None:
    owner, admin = await world.user("owner"), await world.user("admin")
    team = await world.organization(owner)
    await world.join(team, admin, Role.ADMIN)

    with pytest.raises(ForbiddenError):
        await ChangeRole(world.workspaces, world.unit_of_work, world.activity, NoPolicy()).execute(
            await world.actor(admin), team, admin, "owner"
        )


async def test_an_admin_cannot_invite_an_admin_but_an_owner_can(world: _World) -> None:
    owner, admin = await world.user("owner"), await world.user("admin")
    team = await world.organization(owner)
    await world.join(team, admin, Role.ADMIN)

    with pytest.raises(ForbiddenError):
        await world.invite().execute(await world.actor(admin), team, "new@example.com", "admin")
    await world.invite().execute(await world.actor(owner), team, "new@example.com", "admin")

    assert len(world.invitations.rows) == 1


async def test_owner_is_never_an_invitable_role(world: _World) -> None:
    owner = await world.user("owner")
    team = await world.organization(owner)

    with pytest.raises(ForbiddenError):
        await world.invite().execute(await world.actor(owner), team, "new@example.com", "owner")


async def test_the_invited_account_joins_with_the_invited_role(world: _World) -> None:
    owner, guest = await world.user("owner"), await world.user("guest")
    team = await world.organization(owner)
    await world.invite().execute(await world.actor(owner), team, "guest@example.com", "editor")

    joined = await world.accept().execute(await world.actor(guest), world.last_token())

    assert joined.role == "editor"
    assert await world.workspaces.role_of(team, guest) is Role.EDITOR


@pytest.mark.parametrize("verified", [True, False])
async def test_a_link_opens_only_for_its_own_verified_address(
    world: _World, verified: bool
) -> None:
    """A forwarded link is refused to another account; the right address is refused too until
    it is verified, or a signup with somebody else's address could claim their invitation."""
    owner = await world.user("owner")
    stranger = await world.user("stranger")
    unverified = await world.user("guest", verified=False)
    team = await world.organization(owner)
    await world.invite().execute(await world.actor(owner), team, "guest@example.com", "viewer")

    with pytest.raises(InvitationMismatchError):
        await world.accept().execute(
            await world.actor(stranger if verified else unverified), world.last_token()
        )
    assert await world.workspaces.role_of(team, stranger) is None
    assert await world.workspaces.role_of(team, unverified) is None


async def test_a_link_works_once(world: _World) -> None:
    owner, guest = await world.user("owner"), await world.user("guest")
    team = await world.organization(owner)
    await world.invite().execute(await world.actor(owner), team, "guest@example.com", "viewer")
    token = world.last_token()
    await world.accept().execute(await world.actor(guest), token)

    with pytest.raises(InvitationNotFoundError):
        await world.accept().execute(await world.actor(guest), token)


async def test_a_revoked_link_is_dead(world: _World) -> None:
    owner, guest = await world.user("owner"), await world.user("guest")
    team = await world.organization(owner)
    sent = await world.invite().execute(
        await world.actor(owner), team, "guest@example.com", "viewer"
    )
    await RevokeInvitation(world.invitations, world.unit_of_work, world.activity).execute(
        await world.actor(owner), team, sent.id
    )

    with pytest.raises(InvitationNotFoundError):
        await world.accept().execute(await world.actor(guest), world.last_token())


async def test_an_expired_link_is_dead(world: _World) -> None:
    owner, guest = await world.user("owner"), await world.user("guest")
    team = await world.organization(owner)
    await world.invite().execute(await world.actor(owner), team, "guest@example.com", "viewer")
    world.invitations.rows[0] = replace(
        world.invitations.rows[0], expires_at=datetime.now(UTC) - timedelta(seconds=1)
    )

    with pytest.raises(InvitationNotFoundError):
        await world.accept().execute(await world.actor(guest), world.last_token())


async def test_inviting_again_kills_the_first_link(world: _World) -> None:
    owner, guest = await world.user("owner"), await world.user("guest")
    team = await world.organization(owner)
    invite = world.invite()
    await invite.execute(await world.actor(owner), team, "guest@example.com", "viewer")
    first = world.last_token()
    await invite.execute(await world.actor(owner), team, "guest@example.com", "editor")
    second = world.last_token()

    with pytest.raises(InvitationNotFoundError):
        await world.accept().execute(await world.actor(guest), first)
    joined = await world.accept().execute(await world.actor(guest), second)
    assert joined.role == "editor"


async def test_without_the_limiter_nothing_is_sent(world: _World) -> None:
    """Fails closed: every invitation is an email to an address a stranger chose."""
    owner = await world.user("owner")
    team = await world.organization(owner)
    world.limiter.unavailable = True

    with pytest.raises(TooManyRequestsError):
        await world.invite().execute(await world.actor(owner), team, "a@example.com", "viewer")

    assert world.invitations.rows == []
    assert world.sender.sent == []


async def test_a_personal_workspace_cannot_be_shared_or_renamed(world: _World) -> None:
    owner = await world.user("owner")
    actor = await world.actor(owner)

    with pytest.raises(PersonalWorkspaceError):
        await world.invite().execute(
            actor, actor.personal_workspace_id, "guest@example.com", "viewer"
        )
    with pytest.raises(PersonalWorkspaceError):
        await RenameWorkspace(world.workspaces, world.unit_of_work, world.activity).execute(
            actor, actor.personal_workspace_id, "Mine"
        )
