from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.application.common.ports.unit_of_work import UnitOfWork
from src.app.core.logging.logger import get_logger

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.application.common.ports.unit_of_work import AfterCommit

logger = get_logger(__name__)


class SqlAlchemyUnitOfWork(UnitOfWork):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._after_commit: list[AfterCommit] = []

    async def commit(self) -> None:
        await self._session.commit()
        callbacks, self._after_commit = self._after_commit, []
        for callback in callbacks:
            try:
                await callback()
            except Exception:
                logger.exception("An after-commit callback failed")

    async def rollback(self) -> None:
        self._after_commit = []
        await self._session.rollback()

    def after_commit(self, callback: AfterCommit) -> None:
        self._after_commit.append(callback)
