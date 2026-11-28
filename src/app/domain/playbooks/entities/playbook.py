from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Self

from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
from src.app.domain.playbooks.value_objects.os_target import Visibility
from src.app.domain.shared.entity import Entity

if TYPE_CHECKING:
    from src.app.domain.playbooks.entities.playbook_version import PlaybookVersion
    from src.app.domain.playbooks.value_objects.identifiers import VersionId
    from src.app.domain.playbooks.value_objects.os_target import OsTarget, Targets
    from src.app.domain.playbooks.value_objects.playbook_title import PlaybookTitle
    from src.app.domain.playbooks.value_objects.short_id import ShortId
    from src.app.domain.steps.payloads.context import StepContext
    from src.app.domain.users.value_objects.user_id import UserId
    from src.app.domain.workspaces.value_objects import WorkspaceId


@dataclass(eq=False, kw_only=True)
class Playbook(Entity[PlaybookId]):
    """The aggregate root.

    It deliberately does NOT hold its versions. Version count is unbounded, so an aggregate
    that had to be loaded whole before it could be mutated would be a memory bomb. The pure
    invariants live on the entities, the sequencing lives in the use cases, and the row lock
    on this table is the aggregate's concurrency boundary.
    """

    # Narrowed from Entity's `IdT | None`, as on PlaybookVersion: create requires an id.
    id: PlaybookId
    # The latest link's short form (`/r/<short>`): opens nothing the latest link does not.
    short_id: ShortId
    # Where it lives decides who may touch it; `user_id` only records who wrote it (K3).
    workspace_id: WorkspaceId
    user_id: UserId
    title: PlaybookTitle
    targets: Targets
    visibility: Visibility
    # The moving "latest" pull link is off until an owner asks for it. A playbook id is a uuid7
    # and therefore time-ordered, so turning it on publishes this playbook's creation time to
    # anyone holding the link - a disclosure the pinned form avoids by using a uuid4, and one an
    # owner should choose rather than inherit from a deployment.
    latest_link_enabled: bool
    context: StepContext
    current_version_id: VersionId
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None = None
    # FORK_SPEC K5: history only; never followed for access.
    forked_from: VersionId | None = None

    @classmethod
    def create(
        cls,
        *,
        id: PlaybookId,
        short_id: ShortId,
        workspace_id: WorkspaceId,
        user_id: UserId,
        title: PlaybookTitle,
        targets: Targets,
        context: StepContext,
        current_version_id: VersionId,
        created_at: datetime | None = None,
        forked_from: VersionId | None = None,
    ) -> Self:
        """There is deliberately no `visibility` parameter. Nor is there one for
        `latest_link_enabled`.

        Both are access decisions, and a playbook is created with the safe value of
        each: private, so nothing a person or an agent creates is downloadable by anyone
        until someone decides it should be, and no moving link at all. Changing either goes
        through `set_access`, which is where a reader will look for it.

        Both ids are supplied rather than generated here. They are what resolves the
        circular foreign key: this row is inserted first, pointing at a version row that
        does not exist yet, so both values must be known before either INSERT is issued.
        """
        now = created_at or datetime.now(UTC)
        return cls(
            id=id,
            short_id=short_id,
            workspace_id=workspace_id,
            user_id=user_id,
            title=title,
            targets=targets,
            visibility=Visibility.PRIVATE,
            latest_link_enabled=False,
            context=context,
            current_version_id=current_version_id,
            created_at=now,
            updated_at=now,
            forked_from=forked_from,
        )

    @property
    def os_target(self) -> OsTarget | None:
        """UNIVERSAL_SPEC U13: the deprecated single target, or None for more than one."""
        return self.targets.single

    @property
    def is_public(self) -> bool:
        """Satisfies the PullableResource protocol. An unrecognised value reads as not public,
        which is the safe direction: the complement of private is what the purge preserves,
        but access is the opposite question and defaults closed.
        """
        return self.visibility is Visibility.PUBLIC

    @property
    def is_active(self) -> bool:
        return self.deleted_at is None

    def rename(self, title: PlaybookTitle, at: datetime | None = None) -> None:
        self.title = title
        self.updated_at = at or datetime.now(UTC)

    def point_at(self, version: PlaybookVersion, at: datetime | None = None) -> None:
        """Carries the new version's targets and context forward as the defaults for the
        next mint - they are defaults, not properties of the playbook, and each version keeps
        the copy it froze. Never touches visibility."""
        self.current_version_id = version.id
        self.targets = version.targets
        self.context = version.context
        self.updated_at = at or datetime.now(UTC)

    def set_access(
        self,
        *,
        visibility: Visibility | None = None,
        latest_link_enabled: bool | None = None,
        at: datetime | None = None,
    ) -> None:
        """Only what was asked for. A caller that omits a field must not have it written back
        from a value this entity read a moment ago: the repository persists these two columns
        with a targeted UPDATE for the same reason, since a rename running concurrently would
        otherwise restore the visibility it loaded before the change.
        """
        if visibility is not None:
            self.visibility = visibility
        if latest_link_enabled is not None:
            self.latest_link_enabled = latest_link_enabled
        self.updated_at = at or datetime.now(UTC)

    def move_to(self, workspace_id: WorkspaceId, at: datetime | None = None) -> None:
        self.workspace_id = workspace_id
        self.updated_at = at or datetime.now(UTC)

    def soft_delete(self, at: datetime | None = None) -> None:
        """Idempotent. The versions are revoked separately, by the use case, because that is
        a write to another table and this entity does not hold them."""
        if not self.is_active:
            return
        self.deleted_at = self.updated_at = at or datetime.now(UTC)
