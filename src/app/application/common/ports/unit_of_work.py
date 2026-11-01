from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable

AfterCommit = Callable[[], Awaitable[None]]


class UnitOfWork(ABC):
    """Use cases decide when work is durable; repositories never commit."""

    @abstractmethod
    async def commit(self) -> None: ...

    @abstractmethod
    async def rollback(self) -> None: ...

    @abstractmethod
    def after_commit(self, callback: AfterCommit) -> None: ...
