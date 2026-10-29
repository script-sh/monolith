"""The rule store against real Postgres: the native `cidr` type, the unique constraint, and a
delete that cannot reach across playbooks."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

import pytest
from sqlalchemy import text

from src.app.domain.playbooks.errors.playbook_errors import IpRuleExistsError
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
from src.app.domain.playbooks.value_objects.ip_rule import IpRule, IpRuleMode, parse_cidr
from src.app.infrastructure.persistence.sqlalchemy.repositories.ip_rule_repository import (
    SqlAlchemyIpRuleRepository,
)
from tests.integration._playbook_factory import insert_user
from tests.integration.test_purge_with_playbooks import _playbook_for

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.integration


async def two_playbooks(session: AsyncSession) -> tuple[PlaybookId, PlaybookId]:
    owner = await insert_user(session, "rules@example.com", "rulesuser")
    first = await _playbook_for(session, owner, "First")
    second = await _playbook_for(session, owner, "Second")
    return PlaybookId(UUID(first)), PlaybookId(UUID(second))


def allow(playbook: PlaybookId, cidr: str) -> IpRule:
    return IpRule(playbook_id=playbook, mode=IpRuleMode.ALLOW, network=parse_cidr(cidr))


async def test_a_rule_round_trips_through_the_native_cidr_type_in_canonical_form(
    session: AsyncSession,
) -> None:
    first, _ = await two_playbooks(session)
    rules = SqlAlchemyIpRuleRepository(session)

    await rules.add(allow(first, "2001:DB8::/32"))
    await session.commit()

    [stored] = await rules.for_playbook(first)
    assert str(stored.network) == "2001:db8::/32"
    assert stored.id is not None
    assert stored.created_at is not None


async def test_a_duplicate_is_refused_and_leaves_the_transaction_usable(
    session: AsyncSession,
) -> None:
    """The 409 comes from the unique constraint rather than a read-then-insert, which two identical
    POSTs would race. A savepoint is what keeps that violation from poisoning the request's
    transaction for whatever runs after it."""
    first, _ = await two_playbooks(session)
    rules = SqlAlchemyIpRuleRepository(session)
    await rules.add(allow(first, "203.0.113.0/24"))

    with pytest.raises(IpRuleExistsError):
        await rules.add(allow(first, "203.0.113.0/24"))

    await rules.add(allow(first, "198.51.100.0/24"))
    await session.commit()
    assert len(await rules.for_playbook(first)) == 2


async def test_a_rule_cannot_be_removed_through_another_playbook(session: AsyncSession) -> None:
    first, second = await two_playbooks(session)
    rules = SqlAlchemyIpRuleRepository(session)
    added = await rules.add(allow(first, "203.0.113.0/24"))
    assert added.id is not None

    assert not await rules.remove(second, added.id)
    assert await rules.remove(first, added.id)
    assert await rules.for_playbook(first) == []


async def test_the_database_refuses_host_bits_even_if_the_domain_is_bypassed(
    session: AsyncSession,
) -> None:
    first, _ = await two_playbooks(session)

    with pytest.raises(Exception, match="cidr"):
        await session.execute(
            text(
                "INSERT INTO playbook_ip_rules (playbook_id, mode, cidr) "
                "VALUES (:id, 'allow', '10.0.0.1/8')"
            ),
            {"id": first.value},
        )
