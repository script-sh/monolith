"""Machine tokens: create (the secret is returned once), list, revoke (`MACHINES_SPEC.md`).

Every one of them needs **manage** in the workspace (M7): a machine token decides which servers
may run the workspace's private scripts, which is a policy, not authoring.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.domain.users.entities.api_token import DISPLAY_LENGTH, hash_secret
from src.app.domain.workspaces.activity import Action
from src.app.domain.workspaces.errors import (
    InvalidMachineTokenNameError,
    InvalidTokenScopeError,
    MachineTokenLimitError,
    MachineTokenNotFoundError,
)
from src.app.domain.workspaces.machine_tokens import (
    MAX_ACTIVE_MACHINE_TOKENS,
    MAX_EXPIRY_DAYS,
    MAX_MACHINE_TOKEN_NAME,
    MachineToken,
    MachineTokenListing,
    expiry_after,
    new_machine_secret,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.machine_jobs.job import JobRepository
    from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
    from src.app.domain.workspaces.activity import ActivityLog
    from src.app.domain.workspaces.machine_tokens import MachineTokenRepository
    from src.app.domain.workspaces.value_objects import WorkspaceId

MAX_SCOPED_PLAYBOOKS: Final = 100


@dataclass(frozen=True, slots=True)
class ScopedPlaybookDTO:
    id: str
    title: str


@dataclass(frozen=True, slots=True)
class MachineTokenDTO:
    id: int
    name: str
    prefix: str
    all_playbooks: bool
    playbooks: list[ScopedPlaybookDTO]
    created_by: str | None
    created_at: datetime
    expires_at: datetime | None
    last_used_at: datetime | None
    revoked_at: datetime | None


@dataclass(frozen=True, slots=True)
class CreatedMachineTokenDTO:
    token: MachineTokenDTO
    secret: str


def _dto(listing: MachineTokenListing) -> MachineTokenDTO:
    token = listing.token
    assert token.id is not None and token.created_at is not None
    return MachineTokenDTO(
        id=token.id,
        name=token.name,
        prefix=token.prefix,
        all_playbooks=token.all_playbooks,
        playbooks=[
            ScopedPlaybookDTO(id=str(playbook.id.value), title=playbook.title)
            for playbook in listing.playbooks
        ],
        created_by=listing.created_by,
        created_at=token.created_at,
        expires_at=token.expires_at,
        last_used_at=token.last_used_at,
        revoked_at=token.revoked_at,
    )


class CreateMachineToken:
    """The limit is checked without a lock, as for personal tokens: fifty-one costs nothing."""

    def __init__(
        self,
        tokens: MachineTokenRepository,
        playbooks: PlaybookRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> None:
        self._tokens = tokens
        self._playbooks = playbooks
        self._unit_of_work = unit_of_work
        self._activity = activity

    async def execute(
        self,
        actor: Principal,
        workspace_id: WorkspaceId,
        name: str,
        *,
        playbook_ids: Sequence[PlaybookId] | None,
        expires_in_days: int | None,
    ) -> CreatedMachineTokenDTO:
        assert_can(actor, workspace_id, Permission.MANAGE)
        label = name.strip()
        if not label or len(label) > MAX_MACHINE_TOKEN_NAME:
            raise InvalidMachineTokenNameError(
                f"A token name is 1 to {MAX_MACHINE_TOKEN_NAME} characters."
            )
        if expires_in_days is not None and not 1 <= expires_in_days <= MAX_EXPIRY_DAYS:
            raise InvalidTokenScopeError(f"A token expires in 1 to {MAX_EXPIRY_DAYS} days.")
        chosen = await self._scope(workspace_id, playbook_ids)

        now = datetime.now(UTC)
        if await self._tokens.count_active(workspace_id, now) >= MAX_ACTIVE_MACHINE_TOKENS:
            raise MachineTokenLimitError(MAX_ACTIVE_MACHINE_TOKENS)
        secret = new_machine_secret()
        stored = await self._tokens.add(
            MachineToken(
                workspace_id=workspace_id,
                name=label,
                prefix=secret[:DISPLAY_LENGTH],
                token_hash=hash_secret(secret),
                all_playbooks=playbook_ids is None,
                playbook_ids=frozenset(chosen),
                created_by=actor.user_id,
                expires_at=expiry_after(now, expires_in_days),
            )
        )
        await self._activity.record(
            workspace_id,
            actor.user_id,
            Action.MACHINE_TOKEN_CREATED,
            {"token_id": stored.id, "name": label, "all_playbooks": playbook_ids is None},
            now,
        )
        await self._unit_of_work.commit()
        listed = next(
            listing
            for listing in await self._tokens.list_for(workspace_id)
            if listing.token.id == stored.id
        )
        return CreatedMachineTokenDTO(token=_dto(listed), secret=secret)

    async def _scope(
        self, workspace_id: WorkspaceId, playbook_ids: Sequence[PlaybookId] | None
    ) -> set[PlaybookId]:
        """None is every playbook; a list must name at least one, each in this workspace - a
        token scoped to nothing is a token that opens nothing, which is a mistake, not a wish."""
        if playbook_ids is None:
            return set()
        chosen = set(playbook_ids)
        if not chosen or len(chosen) > MAX_SCOPED_PLAYBOOKS:
            raise InvalidTokenScopeError(
                f"Choose 1 to {MAX_SCOPED_PLAYBOOKS} playbooks, or leave the list out for all."
            )
        for playbook_id in chosen:
            playbook = await self._playbooks.get(playbook_id)
            if playbook is None or playbook.workspace_id != workspace_id:
                raise InvalidTokenScopeError("Every chosen playbook must be in this workspace.")
        return chosen


class ListMachineTokens:
    def __init__(self, tokens: MachineTokenRepository) -> None:
        self._tokens = tokens

    async def execute(self, actor: Principal, workspace_id: WorkspaceId) -> list[MachineTokenDTO]:
        assert_can(actor, workspace_id, Permission.MANAGE)
        return [_dto(listing) for listing in await self._tokens.list_for(workspace_id)]


class RevokeMachineToken:
    def __init__(
        self,
        tokens: MachineTokenRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        jobs: JobRepository,
    ) -> None:
        self._tokens = tokens
        self._jobs = jobs
        self._unit_of_work = unit_of_work
        self._activity = activity

    async def execute(self, actor: Principal, workspace_id: WorkspaceId, token_id: int) -> None:
        assert_can(actor, workspace_id, Permission.MANAGE)
        now = datetime.now(UTC)
        if not await self._tokens.revoke(workspace_id, token_id, now):
            raise MachineTokenNotFoundError
        await self._jobs.close_for_machines(await self._jobs.machines_of_token(token_id))
        await self._activity.record(
            workspace_id, actor.user_id, Action.MACHINE_TOKEN_REVOKED, {"token_id": token_id}, now
        )
        await self._unit_of_work.commit()
