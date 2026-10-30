from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime

    from src.app.domain.playbooks.value_objects.identifiers import VersionId


class PullCounter(ABC):
    """Records that /pull served a version.

    Its own transaction, committed independently: the pull's request transaction is read-only
    and is never committed, and a failure here must not be able to abort it.
    """

    @abstractmethod
    async def record(self, version_id: VersionId, at: datetime) -> None: ...
