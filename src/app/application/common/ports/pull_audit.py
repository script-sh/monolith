from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.app.domain.playbooks.repositories.machine_activity_repository import PullEvent


class PullAudit(ABC):
    """Records who a pull served (`MACHINES_SPEC.md` M11).

    Its own transaction, like the pull counter: the pull's request transaction is never
    committed, and a failure here must not be able to abort it.
    """

    @abstractmethod
    async def record(self, event: PullEvent) -> None: ...
