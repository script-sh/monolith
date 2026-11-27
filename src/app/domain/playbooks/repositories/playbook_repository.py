from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime

    from src.app.domain.playbooks.entities.playbook import Playbook
    from src.app.domain.playbooks.entities.playbook_version import PlaybookVersion
    from src.app.domain.playbooks.projections import PlaybookListing
    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
    from src.app.domain.playbooks.value_objects.os_target import Visibility
    from src.app.domain.playbooks.value_objects.playbook_title import PlaybookTitle
    from src.app.domain.playbooks.value_objects.short_id import ShortId
    from src.app.domain.users.value_objects.user_id import UserId
    from src.app.domain.workspaces.value_objects import WorkspaceId


@dataclass(frozen=True, slots=True)
class PlaybookFilter:
    """Both optional and AND-combined. `title_contains` is a literal substring, case-folded:
    `%` and `_` in it match themselves, not anything."""

    title_contains: str | None = None
    tag: str | None = None


class PlaybookRepository(ABC):
    """Reads exclude soft-deleted playbooks, except where a docstring says otherwise."""

    @abstractmethod
    async def add(self, playbook: Playbook, version: PlaybookVersion) -> None:
        """Both rows in one call, because a playbook with zero versions never exists and the
        foreign key between them is deferred to COMMIT. The insert order is a correctness
        requirement, so it is not the caller's to get wrong."""

    @abstractmethod
    async def get(self, playbook_id: PlaybookId) -> Playbook | None: ...

    @abstractmethod
    async def short_id_taken(self, short_id: ShortId) -> bool:
        """Whether a playbook **or a version** has it, deleted ones included: the two share one
        namespace, so `/r/<short>` and `/pull/<short>` always name exactly one thing."""

    @abstractmethod
    async def lock(self, playbook_id: PlaybookId) -> Playbook | None:
        """SELECT ... FOR UPDATE: the aggregate's concurrency boundary.

        It does four things at once, which is why minting takes it before anything else: it
        serialises mints on one playbook, makes max(version_number)+1 correct, closes the
        window between reading the current version and deciding the save changed nothing, and
        stops a mint from slipping past a concurrent soft-delete and leaving an unrevoked
        version behind.
        """

    @abstractmethod
    async def list_in(
        self, workspace_id: WorkspaceId, limit: int, offset: int, matching: PlaybookFilter
    ) -> tuple[list[PlaybookListing], int]:
        """The page and the total in one call, the total counting what the filter matched.
        Scoping by workspace here is a filter on a listing, not an access decision - those go
        through the policy function."""

    @abstractmethod
    async def move(self, playbook_id: PlaybookId, workspace_id: WorkspaceId, at: datetime) -> None:
        """Workspace and timestamp only, under the playbook row lock (WORKSPACES_SPEC K19)."""

    @abstractmethod
    async def rename(self, playbook_id: PlaybookId, title: PlaybookTitle, at: datetime) -> None:
        """Title and timestamp only.

        A rename is the one write path that deliberately takes no row lock, on the grounds
        that it touches a column nothing else reads to make a decision. Going through the
        blanket `update` would make that false: it writes back `current_version_id` and
        `deleted_at` from a read taken without the lock, so a rename racing a mint could
        reset the current version - which is what the moving pull link resolves through -
        and a rename racing a delete could clear `deleted_at` while the versions stay
        revoked. A targeted UPDATE restores the premise instead of overturning it with
        contention.
        """

    @abstractmethod
    async def set_access(
        self,
        playbook_id: PlaybookId,
        *,
        visibility: Visibility | None,
        latest_link_enabled: bool | None,
        at: datetime,
    ) -> None:
        """Writes only the access columns that were supplied, and nothing else.

        Not folded into `update`, which deliberately refuses to touch visibility: a rename
        reads its playbook without a row lock, so a blanket UPDATE would let it write back the
        visibility it loaded a moment before somebody made the playbook private - returning 200
        from both requests and quietly restoring public.
        """

    @abstractmethod
    async def update(self, playbook: Playbook) -> None:
        """Writes the mutable columns. A repository returns a detached entity, so mutating it
        otherwise has no effect at all. Does not write visibility, which nothing in this
        slice changes."""

    @abstractmethod
    async def revoke_all_versions(self, playbook_id: PlaybookId, at: datetime) -> int:
        """Conditional UPDATE ... WHERE revoked_at IS NULL, returning the count. Conditional
        rather than blanket so an already-revoked version keeps the timestamp that says when
        its link actually died."""

    # The purge partition (WORKSPACES_SPEC K20). The first two must between them cover EVERY
    # row in the departing user's personal workspace, or deleting that workspace raises on its
    # NO ACTION foreign key; the third settles what they wrote anywhere else. The purge commits
    # per batch, so a gap here would wedge the account-erasure sweep on every later run.
    @abstractmethod
    async def move_non_private(self, from_workspace: WorkspaceId, to_workspace: WorkspaceId) -> int:
        """WHERE workspace_id = :from_workspace AND visibility <> 'private'.

        Deliberately the COMPLEMENT rather than `= 'public'`, so this and the method below
        are total for any value the column can ever hold - not only the two the CHECK
        constraint admits. Soft-deleted playbooks are included: the account is going, so
        every one of its rows has to be settled one way or the other.

        The complement sits on this side rather than on the deletion side because an
        unrecognised value is not evidence that a row is private, and preserving content is
        what this move is for. If the CHECK were ever dropped, a stray value would then be
        preserved on the ghost rather than destroyed.
        """

    @abstractmethod
    async def delete_private_in(self, workspace_id: WorkspaceId) -> int:
        """WHERE workspace_id = :workspace_id AND visibility = 'private' - an exact match,
        because this one destroys data and destruction must require a positive determination.

        A private playbook in a personal workspace is the departing owner's own words and no
        third party can pull a private link, so there is nothing to preserve and something to
        erase. Versions and assembly rows cascade with it; CAS steps do not, because they are
        global and hold no personal data.
        """

    @abstractmethod
    async def reassign_author(self, from_user: UserId, to_user: UserId) -> int:
        """Every remaining row the user wrote, in any workspace: an organisation keeps what was
        written for it, and the author column must stop naming a user who is about to vanish."""
