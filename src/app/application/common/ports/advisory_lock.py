from abc import ABC, abstractmethod


class AdvisoryLock(ABC):
    """A named lock held for the life of a database session."""

    @abstractmethod
    async def try_acquire(self, name: str) -> bool:
        """False when somebody else holds it, so an overlapping run can exit instead of
        doing the same work twice."""
