from __future__ import annotations

from abc import ABC, abstractmethod


class CapabilityResolver(ABC):
    @abstractmethod
    async def resolve[C](self, cls: type[C]) -> C: ...
