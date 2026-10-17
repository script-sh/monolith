from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from src.app.domain.steps.entities.step import Step
from src.app.domain.steps.errors.step_errors import ModuleNotRegisteredError
from src.app.domain.steps.repositories.step_repository import StepRepository
from src.app.domain.steps.value_objects.module_name import ModuleName
from src.app.domain.steps.value_objects.step_hash import StepHash
from src.app.infrastructure.persistence.sqlalchemy.models.step_model import ModuleModel, StepModel

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.domain.steps.services.step_factory import CanonicalStep


class SqlAlchemyStepRepository(StepRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def store_all(self, steps: Sequence[CanonicalStep]) -> None:
        if not steps:
            return

        modules = await self._module_ids({step.module for step in steps})

        # Deduplicated because one version may legitimately run the same step twice, and
        # sorted because two transactions inserting overlapping sets in different orders
        # would take PostgreSQL's speculative-insertion locks in opposite orders and
        # deadlock. A total order on the key removes the cycle - which is also why this
        # method takes the whole batch rather than being called once per step.
        unique = {step.hash_id.value: step for step in steps}
        rows = [
            {
                "hash_id": hash_id,
                "payload": dict(unique[hash_id].document),
                "module_id": modules[unique[hash_id].module],
            }
            for hash_id in sorted(unique)
        ]

        # Returns nothing for a hash that already exists, which is why this reports nothing:
        # an empty result means "already stored" exactly as often as it would mean "stored
        # nothing", and a caller given a count would eventually read it the second way.
        await self._session.execute(
            pg_insert(StepModel).values(rows).on_conflict_do_nothing(index_elements=["hash_id"])
        )

    async def get_many(self, hashes: Sequence[StepHash]) -> dict[StepHash, Step]:
        if not hashes:
            return {}

        result = await self._session.execute(
            select(StepModel, ModuleModel.name)
            .join(ModuleModel, StepModel.module_id == ModuleModel.id)
            .where(StepModel.hash_id.in_([step_hash.value for step_hash in hashes]))
        )
        return {
            StepHash(model.hash_id): Step(
                hash_id=StepHash(model.hash_id),
                payload=model.payload,
                module=ModuleName(module_name),
                created_at=model.created_at,
            )
            for model, module_name in result.all()
        }

    async def _module_ids(self, modules: set[ModuleName]) -> dict[ModuleName, int]:
        """Resolved in one statement before the batch rather than inline.

        A correlated subquery would insert zero rows for a module with no seeded row and
        surface three statements later as a foreign-key violation naming the wrong thing. A
        missing row here is a deployment defect - the enum and the table disagree - so it is
        loud and it is a 500, never a 422 blamed on the caller.
        """
        names = [module.value for module in modules]
        result = await self._session.execute(
            select(ModuleModel.id, ModuleModel.name).where(ModuleModel.name.in_(names))
        )
        found = {ModuleName(name): module_id for module_id, name in result.all()}
        for module in modules:
            if module not in found:
                raise ModuleNotRegisteredError(module.value)
        return found
