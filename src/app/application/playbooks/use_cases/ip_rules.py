"""Who may pull a playbook, by network. Owner-only, through the one access policy.

The decision these rules make lives in `ip_rules_allow`; this module only stores and lists them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.domain.playbooks.errors.playbook_errors import (
    IpRuleLimitError,
    IpRuleNotFoundError,
    PlaybookNotFoundError,
)
from src.app.domain.playbooks.value_objects.ip_rule import (
    MAX_RULES_PER_PLAYBOOK,
    IpRule,
    IpRuleMode,
    parse_cidr,
)

if TYPE_CHECKING:
    from datetime import datetime

    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.playbooks.repositories.ip_rule_repository import IpRuleRepository
    from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId


@dataclass(frozen=True, slots=True)
class IpRuleDTO:
    id: int
    mode: str
    cidr: str
    created_at: datetime


def _dto(rule: IpRule) -> IpRuleDTO:
    assert rule.id is not None and rule.created_at is not None
    return IpRuleDTO(
        id=rule.id, mode=rule.mode.value, cidr=str(rule.network), created_at=rule.created_at
    )


async def _require(
    playbooks: PlaybookRepository,
    actor: Principal,
    playbook_id: PlaybookId,
    permission: Permission,
) -> None:
    playbook = await playbooks.get(playbook_id)
    if playbook is None:
        raise PlaybookNotFoundError
    assert_can(actor, playbook.workspace_id, permission)


class ListIpRules:
    def __init__(self, playbooks: PlaybookRepository, rules: IpRuleRepository) -> None:
        self._playbooks = playbooks
        self._rules = rules

    async def execute(self, actor: Principal, playbook_id: PlaybookId) -> list[IpRuleDTO]:
        await _require(self._playbooks, actor, playbook_id, Permission.VIEW)
        return [_dto(rule) for rule in await self._rules.for_playbook(playbook_id)]


class AddIpRule:
    """The limit is checked before the insert and not under a lock, so two concurrent additions
    at forty-nine can both land. Fifty-one rules cost nothing a pull would notice; serialising
    every rule write per playbook to prevent it would."""

    def __init__(
        self, playbooks: PlaybookRepository, rules: IpRuleRepository, unit_of_work: UnitOfWork
    ) -> None:
        self._playbooks = playbooks
        self._rules = rules
        self._unit_of_work = unit_of_work

    async def execute(
        self, actor: Principal, playbook_id: PlaybookId, *, mode: IpRuleMode, cidr: str
    ) -> IpRuleDTO:
        await _require(self._playbooks, actor, playbook_id, Permission.MANAGE)
        network = parse_cidr(cidr)
        if len(await self._rules.for_playbook(playbook_id)) >= MAX_RULES_PER_PLAYBOOK:
            raise IpRuleLimitError(MAX_RULES_PER_PLAYBOOK)
        added = await self._rules.add(IpRule(playbook_id=playbook_id, mode=mode, network=network))
        await self._unit_of_work.commit()
        return _dto(added)


class RemoveIpRule:
    def __init__(
        self, playbooks: PlaybookRepository, rules: IpRuleRepository, unit_of_work: UnitOfWork
    ) -> None:
        self._playbooks = playbooks
        self._rules = rules
        self._unit_of_work = unit_of_work

    async def execute(self, actor: Principal, playbook_id: PlaybookId, rule_id: int) -> None:
        await _require(self._playbooks, actor, playbook_id, Permission.MANAGE)
        if not await self._rules.remove(playbook_id, rule_id):
            raise IpRuleNotFoundError
        await self._unit_of_work.commit()
