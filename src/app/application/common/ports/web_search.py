from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


class WebSearchUnavailableError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class WebResult:
    title: str
    url: str
    snippet: str


class WebSearch(ABC):
    """A search engine for the assistant (`WEB_SEARCH_SPEC.md` W2). Only the query leaves the
    platform."""

    enabled: bool

    @abstractmethod
    async def search(self, query: str, limit: int) -> list[WebResult]: ...
