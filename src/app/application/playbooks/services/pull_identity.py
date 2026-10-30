"""Who a pull or a run report says it is, as far as `/pull` cares (`WORKSPACES_SPEC.md` K8)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.app.domain.users.entities.api_token import hash_secret, looks_like_a_token

if TYPE_CHECKING:
    from src.app.domain.users.repositories.api_token_repository import ApiTokenRepository
    from src.app.domain.workspaces.repositories import WorkspaceRepository
    from src.app.domain.workspaces.value_objects import Role, WorkspaceId


@dataclass(frozen=True, slots=True)
class PresentedToken:
    """`token_hash` is set for any token that belongs to somebody, member or not, so its last use
    can be stamped; `role` only when that somebody is a member of the workspace."""

    token_hash: str | None = None
    role: Role | None = None


class PullIdentity:
    def __init__(self, tokens: ApiTokenRepository, workspaces: WorkspaceRepository) -> None:
        self._tokens = tokens
        self._workspaces = workspaces

    async def resolve(self, bearer: str | None, workspace_id: WorkspaceId) -> PresentedToken:
        """Read on every request and never cached (W11): a member removed a moment ago is a
        stranger on the very next pull. Anything that is not a live token is no token at all."""
        if bearer is None or not looks_like_a_token(bearer):
            return PresentedToken()
        token_hash = hash_secret(bearer)
        owner = await self._tokens.owner_of(token_hash)
        if owner is None:
            return PresentedToken()
        return PresentedToken(
            token_hash=token_hash, role=await self._workspaces.role_of(workspace_id, owner)
        )
