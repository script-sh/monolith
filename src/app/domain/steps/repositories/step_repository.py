from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from src.app.domain.steps.entities.step import Step
    from src.app.domain.steps.services.step_factory import CanonicalStep
    from src.app.domain.steps.value_objects.step_hash import StepHash


class StepRepository(ABC):
    """The content-addressed store. Rows are global, immutable and shared between playbooks
    and between users, so nothing here updates or deletes."""

    @abstractmethod
    async def store_all(self, steps: Sequence[CanonicalStep]) -> None:
        """Idempotent bulk upsert.

        Deduplicates by hash and inserts in sorted hash order. The ordering is not tidiness:
        two transactions inserting overlapping sets in different orders would take
        PostgreSQL's speculative-insertion locks in opposite orders and deadlock.

        Reports nothing on purpose. ON CONFLICT DO NOTHING returns no row for a hash that
        already exists, so an empty result says "already stored" just as often as it would
        say "stored nothing" - and reading it the second way would be wrong.
        """

    @abstractmethod
    async def get_many(self, hashes: Sequence[StepHash]) -> dict[StepHash, Step]:
        """Bulk, because assembling one version's response otherwise costs a query per step."""
