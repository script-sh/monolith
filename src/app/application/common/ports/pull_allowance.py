from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.app.domain.playbooks.value_objects.identifiers import VersionId


class PullAllowance(ABC):
    """Spends one use of a counted link (`POLICIES_SPEC.md` P9): one conditional UPDATE in a
    transaction of its own, since the pull's request transaction is never committed."""

    @abstractmethod
    async def spend(self, version_id: VersionId) -> bool:
        """False when the link has no use left."""
