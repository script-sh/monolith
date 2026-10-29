from __future__ import annotations

import ipaddress
from typing import TYPE_CHECKING

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from src.app.domain.playbooks.errors.playbook_errors import IpRuleExistsError
from src.app.domain.playbooks.repositories.ip_rule_repository import IpRuleRepository
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
from src.app.domain.playbooks.value_objects.ip_rule import IpRule, IpRuleMode
from src.app.infrastructure.persistence.sqlalchemy.models.ip_rule_model import IpRuleModel

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


def _to_entity(model: IpRuleModel) -> IpRule:
    return IpRule(
        id=model.id,
        playbook_id=PlaybookId(model.playbook_id),
        mode=IpRuleMode(model.mode),
        network=ipaddress.ip_network(str(model.cidr)),
        created_at=model.created_at,
    )


class SqlAlchemyIpRuleRepository(IpRuleRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def for_playbook(self, playbook_id: PlaybookId) -> list[IpRule]:
        rows = await self._session.scalars(
            select(IpRuleModel)
            .where(IpRuleModel.playbook_id == playbook_id.value)
            .order_by(IpRuleModel.created_at, IpRuleModel.id)
        )
        return [_to_entity(row) for row in rows]

    async def add(self, rule: IpRule) -> IpRule:
        model = IpRuleModel(
            playbook_id=rule.playbook_id.value, mode=rule.mode.value, cidr=str(rule.network)
        )
        # A savepoint, so the unique violation that answers 409 does not poison the caller's
        # transaction - the check-then-insert alternative races two identical POSTs.
        try:
            async with self._session.begin_nested():
                self._session.add(model)
                await self._session.flush()
        except IntegrityError as exc:
            raise IpRuleExistsError from exc
        await self._session.refresh(model)
        return _to_entity(model)

    async def remove(self, playbook_id: PlaybookId, rule_id: int) -> bool:
        deleted = await self._session.execute(
            delete(IpRuleModel)
            .where(IpRuleModel.id == rule_id, IpRuleModel.playbook_id == playbook_id.value)
            .returning(IpRuleModel.id)
        )
        return deleted.scalar_one_or_none() is not None
