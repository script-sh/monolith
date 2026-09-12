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
    from src.app.domain.playbooks.value_objects.os_target import OsTarget
    from src.app.domain.playbooks.value_objects.playbook_title import PlaybookTitle
    from src.app.domain.steps.payloads.context import StepContext
    from src.app.domain.users.value_objects.user_id import UserId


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
    user_id: UserId
    title: PlaybookTitle
    os_target: OsTarget
    visibility: Visibility
    context: StepContext
    current_version_id: VersionId
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None = None

    @classmethod
    def create(
        cls,
        *,
        id: PlaybookId,
        user_id: UserId,
        title: PlaybookTitle,
        os_target: OsTarget,
        context: StepContext,
        current_version_id: VersionId,
        created_at: datetime | None = None,
    ) -> Self:
        """There is deliberately no `visibility` parameter.

        The column has no API surface, so nothing can legitimately pass one, and an
        overridable default would make "written once, always public" a hope rather than a
        fact. Phase 3 adds the transition to private as an explicit method, which is where a
        reader will look for it.

        Both ids are supplied rather than generated here. They are what resolves the circular
        foreign key: this row is inserted first, pointing at a version row that does not
        exist yet, so both values must be known before either INSERT is issued.
        """
        now = created_at or datetime.now(UTC)
        return cls(
            id=id,
            user_id=user_id,
            title=title,
            os_target=os_target,
            visibility=Visibility.PUBLIC,
            context=context,
            current_version_id=current_version_id,
            created_at=now,
            updated_at=now,
        )

    @property
    def owner_id(self) -> int:
        """Satisfies the OwnedResource protocol, so this plugs into the one authorization
        policy without that function changing."""
        return self.user_id.value

    @property
    def is_active(self) -> bool:
        return self.deleted_at is None

    def rename(self, title: PlaybookTitle, at: datetime | None = None) -> None:
        self.title = title
        self.updated_at = at or datetime.now(UTC)

    def point_at(self, version: PlaybookVersion, at: datetime | None = None) -> None:
        """Carries the new version's os_target and context forward as the defaults for the
        next mint - they are defaults, not properties of the playbook, and each version keeps
        the copy it froze. Never touches visibility."""
        self.current_version_id = version.id
        self.os_target = version.os_target
        self.context = version.context
        self.updated_at = at or datetime.now(UTC)

    def soft_delete(self, at: datetime | None = None) -> None:
        """Idempotent. The versions are revoked separately, by the use case, because that is
        a write to another table and this entity does not hold them."""
        if not self.is_active:
            return
        self.deleted_at = self.updated_at = at or datetime.now(UTC)
