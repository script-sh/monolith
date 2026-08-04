from abc import ABC, abstractmethod


class UnitOfWork(ABC):
    """Use cases decide when work is durable; repositories never commit."""

    @abstractmethod
    async def commit(self) -> None: ...

    @abstractmethod
    async def rollback(self) -> None: ...
