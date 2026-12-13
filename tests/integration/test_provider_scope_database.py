"""D13 and H1 of ORGANIZATIONS_SPEC: a workspace resolves its scope's providers and nothing else,
and a reference that misses is refused, never sent to the platform. With no organisation in the
product yet these rows are written by hand."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from src.app.application.common.ports.ai_models import AssignedModel, UnreachableAssignment
from src.app.domain.ai.assignments import Purpose
from src.app.domain.ai.providers import ProviderScope
from src.app.domain.workspaces.organizations import OrganizationId
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.infrastructure.persistence.sqlalchemy.repositories.ai_assignment_repository import (
    SqlAlchemyAiRouting,
    SqlAlchemyAssignmentRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.ai_provider_repository import (
    SqlAlchemyProviderRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.workspace_repository import (
    SqlAlchemyWorkspaceRepository,
)
from tests._doubles import personal_workspace
from tests.integration._playbook_factory import insert_user

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.integration


async def workspace(session: AsyncSession, kind: str, organization: UUID | None = None) -> UUID:
    identity = uuid4()
    await session.execute(
        text("INSERT INTO workspaces (id, kind, name, organization_id) VALUES (:i, :k, 'W', :o)"),
        {"i": identity, "k": kind, "o": organization},
    )
    return identity


async def provider(
    session: AsyncSession, name: str, *, workspace_id: UUID | None, organization: UUID | None
) -> UUID:
    identity = uuid4()
    await session.execute(
        text(
            "INSERT INTO ai_providers (id, workspace_id, organization_id, kind, name, key_sealed, "
            "key_hint, created_at, updated_at) "
            "VALUES (:i, :w, :o, 'openai', :n, 'x', '', now(), now())"
        ),
        {"i": identity, "w": workspace_id, "o": organization, "n": name},
    )
    return identity


async def assign(session: AsyncSession, workspace_id: UUID, provider_id: UUID) -> None:
    await session.execute(
        text(
            "INSERT INTO ai_assignments (workspace_id, purpose, provider_id, model, "
            "max_output_tokens, updated_at) VALUES (:w, 'generate', :p, 'm', 2048, now())"
        ),
        {"w": workspace_id, "p": provider_id},
    )


async def test_a_workspace_reads_only_the_providers_of_its_scope(session: AsyncSession) -> None:
    user = await insert_user(session, "scope@example.com", "scope")
    organization = uuid4()
    await session.execute(
        text("INSERT INTO organizations (id, name) VALUES (:o, 'Org')"), {"o": organization}
    )
    inside = await workspace(session, "team", organization)
    standalone = await workspace(session, "team")
    wallet = await provider(session, "Wallet", workspace_id=None, organization=organization)
    own = await provider(session, "Own", workspace_id=standalone, organization=None)
    stray = await provider(session, "Stray", workspace_id=inside, organization=None)
    repository = SqlAlchemyProviderRepository(session)
    personal = personal_workspace(user)

    seen = {
        "inside": [p.provider.id for p in await repository.listing(WorkspaceId(inside))],
        "standalone": [p.provider.id for p in await repository.listing(WorkspaceId(standalone))],
        "personal": await repository.listing(personal),
    }

    assert seen == {"inside": [wallet], "standalone": [own], "personal": []}
    assert await repository.get(WorkspaceId(inside), stray) is None
    assert await repository.get(WorkspaceId(standalone), wallet) is None
    assert await repository.get(personal, wallet) is None
    found = await repository.get(WorkspaceId(inside), wallet)
    assert found is not None
    assert found.scope == ProviderScope.of_organization(OrganizationId(organization))
    assert (
        await repository.get_in(ProviderScope.of_organization(OrganizationId(organization)), own)
        is None
    )
    assert await repository.count(ProviderScope.of_workspace(WorkspaceId(standalone))) == 1


async def test_an_assignment_naming_a_provider_outside_its_scope_is_unreachable_not_the_platform(
    session: AsyncSession,
) -> None:
    organization = uuid4()
    await session.execute(
        text("INSERT INTO organizations (id, name) VALUES (:o, 'Org')"), {"o": organization}
    )
    inside = await workspace(session, "team", organization)
    outsider = await workspace(session, "team")
    wallet = await provider(session, "Wallet", workspace_id=None, organization=organization)
    await assign(session, inside, wallet)
    await assign(session, outsider, wallet)
    routing = SqlAlchemyAiRouting(session)

    reached = await routing.assignment(WorkspaceId(inside), Purpose.GENERATE)
    refused = await routing.assignment(WorkspaceId(outsider), Purpose.GENERATE)
    listed = await SqlAlchemyAssignmentRepository(session).listing(WorkspaceId(outsider))

    assert isinstance(reached, AssignedModel)
    assert reached.provider_id == wallet
    assert isinstance(refused, UnreachableAssignment)
    assert refused.provider_id == wallet
    assert listed == []


async def test_a_provider_has_exactly_one_owner_and_names_are_unique_per_scope(
    session: AsyncSession,
) -> None:
    organization = uuid4()
    await session.execute(
        text("INSERT INTO organizations (id, name) VALUES (:o, 'Org')"), {"o": organization}
    )
    team = await workspace(session, "team")
    await provider(session, "Same", workspace_id=None, organization=organization)
    await provider(session, "Same", workspace_id=team, organization=None)
    await session.commit()

    with pytest.raises(IntegrityError):
        await provider(session, "Same", workspace_id=None, organization=organization)
    await session.rollback()
    with pytest.raises(IntegrityError):
        await provider(session, "Both", workspace_id=team, organization=organization)
    await session.rollback()
    with pytest.raises(IntegrityError):
        await provider(session, "Neither", workspace_id=None, organization=None)


async def test_the_standalone_quota_counts_teams_outside_organisations_only(
    session: AsyncSession,
) -> None:
    user = await insert_user(session, "quota@example.com", "quota")
    organization = uuid4()
    await session.execute(
        text("INSERT INTO organizations (id, name) VALUES (:o, 'Org')"), {"o": organization}
    )
    free, inside = await workspace(session, "team"), await workspace(session, "team", organization)
    for held in (free, inside):
        await session.execute(
            text(
                "INSERT INTO workspace_members (workspace_id, user_id, role) "
                "VALUES (:w, :u, 'owner')"
            ),
            {"w": held, "u": user.value},
        )

    counted = await SqlAlchemyWorkspaceRepository(session).count_owned_standalone_teams(user)
    owned = await SqlAlchemyWorkspaceRepository(session).standalone_teams_of_owner(user)

    assert counted == 1
    assert [found for found, _, _ in owned] == [WorkspaceId(free)]
