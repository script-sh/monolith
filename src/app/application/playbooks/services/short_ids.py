"""Handing out a short id (`ShortId`) that nothing holds yet.

A collision at 62^8 is not expected in the life of the product, but it would not be loud: the
unique index refuses only within one table, and a version and a playbook sharing an id would make
`/r/<short>` serve whichever resolves first. So every candidate is checked against both tables
and redrawn when taken. The index stays the backstop for two concurrent publishes drawing the
same fresh value, which surfaces as a failed publish, never a wrong link.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from src.app.domain.playbooks.value_objects.short_id import ShortId

if TYPE_CHECKING:
    from collections.abc import Callable

    from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository

MAX_DRAWS: Final = 8


class ShortIdsExhaustedError(RuntimeError):
    """Eight taken draws in a row means the source is broken, not that the space is full."""


async def issue_short_id(
    playbooks: PlaybookRepository, draw: Callable[[], ShortId] = ShortId.random
) -> ShortId:
    for _ in range(MAX_DRAWS):
        candidate = draw()
        if not await playbooks.short_id_taken(candidate):
            return candidate
    raise ShortIdsExhaustedError
