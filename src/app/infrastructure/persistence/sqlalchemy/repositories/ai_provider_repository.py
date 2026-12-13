from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError

from src.app.application.ai.providers import ProviderInUseError
from src.app.domain.ai.assignments import Purpose
from src.app.domain.ai.chat_models import platform_entry
from src.app.domain.ai.providers import (
    MAX_NAME,
    STATUS_AFTER,
    Provider,
    ProviderKind,
    ProviderListing,
    ProviderRepository,
    ProviderScope,
    ProviderStatus,
    Rehomed,
    Renamed,
)
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.organizations import OrganizationId
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.infrastructure.persistence.sqlalchemy.models.ai_model import (
    AiAssignmentModel,
    AiChatModelModel,
    AiProviderModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.user_model import UserModel
from src.app.infrastructure.persistence.sqlalchemy.models.workspace_model import WorkspaceModel
from src.app.infrastructure.persistence.sqlalchemy.repositories.ai_chat_model_repository import (
    SqlAlchemyChatModelRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.provider_scope import (
    owned_by,
    resolved_by,
)

if TYPE_CHECKING:
    import uuid
    from datetime import datetime

    from sqlalchemy import Select
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.domain.ai.providers import ProviderChange, ProviderFailure


def _scope(model: AiProviderModel) -> ProviderScope:
    if model.organization_id is not None:
        return ProviderScope.of_organization(OrganizationId(model.organization_id))
    assert model.workspace_id is not None
    return ProviderScope.of_workspace(WorkspaceId(model.workspace_id))


def _provider(model: AiProviderModel) -> Provider:
    return Provider(
        id=model.id,
        scope=_scope(model),
        kind=ProviderKind(model.kind),
        name=model.name,
        base_url=model.base_url,
        key_sealed=model.key_sealed,
        key_hint=model.key_hint,
        status=ProviderStatus(model.status),
        last_error=model.last_error,
        last_error_at=model.last_error_at,
        last_used_at=model.last_used_at,
        last_tested_at=model.last_tested_at,
        disabled_at=model.disabled_at,
        created_by=None if model.created_by is None else UserId(model.created_by),
        created_at=model.created_at,
    )


def _workspaces_of(scope: ProviderScope) -> Select[tuple[uuid.UUID]]:
    if scope.organization_id is not None:
        return select(WorkspaceModel.id).where(
            WorkspaceModel.organization_id == scope.organization_id.value
        )
    assert scope.workspace_id is not None
    return select(WorkspaceModel.id).where(WorkspaceModel.id == scope.workspace_id.value)


class SqlAlchemyProviderRepository(ProviderRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def listing(self, workspace_id: WorkspaceId) -> list[ProviderListing]:
        rows = await self._session.execute(
            select(AiProviderModel, UserModel.username)
            .join(WorkspaceModel, resolved_by(WorkspaceModel))
            .outerjoin(UserModel, UserModel.id == AiProviderModel.created_by)
            .where(WorkspaceModel.id == workspace_id.value)
            .order_by(AiProviderModel.created_at, AiProviderModel.id)
        )
        return [ProviderListing(_provider(model), username) for model, username in rows.tuples()]

    async def listing_of(self, scope: ProviderScope) -> list[ProviderListing]:
        rows = await self._session.execute(
            select(AiProviderModel, UserModel.username)
            .outerjoin(UserModel, UserModel.id == AiProviderModel.created_by)
            .where(owned_by(scope))
            .order_by(AiProviderModel.created_at, AiProviderModel.id)
        )
        return [ProviderListing(_provider(model), username) for model, username in rows.tuples()]

    async def get(self, workspace_id: WorkspaceId, provider_id: uuid.UUID) -> Provider | None:
        model = await self._session.scalar(
            select(AiProviderModel)
            .join(WorkspaceModel, resolved_by(WorkspaceModel))
            .where(AiProviderModel.id == provider_id, WorkspaceModel.id == workspace_id.value)
        )
        return None if model is None else _provider(model)

    async def get_in(self, scope: ProviderScope, provider_id: uuid.UUID) -> Provider | None:
        model = await self._session.scalar(
            select(AiProviderModel).where(AiProviderModel.id == provider_id, owned_by(scope))
        )
        return None if model is None else _provider(model)

    async def count(self, scope: ProviderScope) -> int:
        counted = await self._session.scalar(
            select(func.count()).select_from(AiProviderModel).where(owned_by(scope))
        )
        return int(counted or 0)

    async def name_taken(
        self, scope: ProviderScope, name: str, *, other_than: uuid.UUID | None = None
    ) -> bool:
        query = select(AiProviderModel.id).where(owned_by(scope), AiProviderModel.name == name)
        if other_than is not None:
            query = query.where(AiProviderModel.id != other_than)
        return await self._session.scalar(query.limit(1)) is not None

    async def add(self, provider: Provider) -> None:
        self._session.add(
            AiProviderModel(
                id=provider.id,
                workspace_id=(
                    None
                    if provider.scope.workspace_id is None
                    else provider.scope.workspace_id.value
                ),
                organization_id=(
                    None
                    if provider.scope.organization_id is None
                    else provider.scope.organization_id.value
                ),
                kind=provider.kind.value,
                funding=provider.funding.value,
                name=provider.name,
                base_url=provider.base_url,
                key_sealed=provider.key_sealed,
                key_hint=provider.key_hint,
                status=provider.status.value,
                created_by=None if provider.created_by is None else provider.created_by.value,
                created_at=provider.created_at,
                updated_at=provider.created_at,
            )
        )
        await self._session.flush()

    async def change(
        self,
        scope: ProviderScope,
        provider_id: uuid.UUID,
        change: ProviderChange,
        at: datetime,
    ) -> Provider | None:
        values: dict[str, Any] = {"updated_at": at}
        if change.name is not None:
            values["name"] = change.name
        if change.base_url is not None:
            values["base_url"] = change.base_url
        if change.key_sealed is not None:
            values.update(
                key_sealed=change.key_sealed,
                key_hint=change.key_hint,
                status=ProviderStatus.OK.value,
                last_tested_at=None,
                last_error=None,
                last_error_at=None,
            )
        if change.disabled is True:
            values["disabled_at"] = func.coalesce(AiProviderModel.disabled_at, at)
        elif change.disabled is False:
            values["disabled_at"] = None
        model = await self._session.scalar(
            update(AiProviderModel)
            .where(AiProviderModel.id == provider_id, owned_by(scope))
            .values(**values)
            .returning(AiProviderModel)
            .execution_options(synchronize_session=False)
        )
        return None if model is None else _provider(model)

    async def remove(self, scope: ProviderScope, provider_id: uuid.UUID) -> Provider | None:
        try:
            async with self._session.begin_nested():
                await self._session.execute(
                    delete(AiAssignmentModel).where(
                        AiAssignmentModel.provider_id == provider_id,
                        AiAssignmentModel.workspace_id.in_(_workspaces_of(scope)),
                        AiAssignmentModel.purpose == Purpose.AGENT.value,
                    )
                )
                model = await self._session.scalar(
                    delete(AiProviderModel)
                    .where(AiProviderModel.id == provider_id, owned_by(scope))
                    .returning(AiProviderModel)
                )
        except IntegrityError as exc:
            raise ProviderInUseError from exc
        return None if model is None else _provider(model)

    async def rehome(self, team: WorkspaceId, organization: OrganizationId) -> Rehomed:
        candidates = (
            (
                await self._session.execute(
                    select(AiProviderModel.id, AiProviderModel.name)
                    .where(AiProviderModel.workspace_id == team.value)
                    .order_by(AiProviderModel.created_at, AiProviderModel.id)
                )
            )
            .tuples()
            .all()
        )
        taken = set(
            await self._session.scalars(
                select(AiProviderModel.name).where(
                    AiProviderModel.organization_id == organization.value
                )
            )
        )
        renamed: list[Renamed] = []
        for provider_id, name in candidates:
            final = name
            if name in taken:
                final = f"{name[: MAX_NAME - 11]} ({str(provider_id)[:8]})"
                renamed.append(Renamed(provider_id, name, final))
            taken.add(final)
            await self._session.execute(
                update(AiProviderModel)
                .where(AiProviderModel.id == provider_id)
                .values(workspace_id=None, organization_id=organization.value, name=final)
                .execution_options(synchronize_session=False)
            )
        return Rehomed([provider_id for provider_id, _ in candidates], renamed)

    async def drop_references(
        self, team: WorkspaceId, organization: OrganizationId, at: datetime
    ) -> tuple[int, int]:
        of_organization = select(AiProviderModel.id).where(
            AiProviderModel.organization_id == organization.value
        )
        chat_models = await self._session.execute(
            delete(AiChatModelModel)
            .where(
                AiChatModelModel.workspace_id == team.value,
                AiChatModelModel.provider_id.in_(of_organization),
            )
            .returning(AiChatModelModel.id)
        )
        assignments = await self._session.execute(
            delete(AiAssignmentModel)
            .where(
                AiAssignmentModel.workspace_id == team.value,
                AiAssignmentModel.provider_id.in_(of_organization),
            )
            .returning(AiAssignmentModel.workspace_id)
        )
        has_default = await self._session.scalar(
            select(AiChatModelModel.id)
            .where(AiChatModelModel.workspace_id == team.value, AiChatModelModel.is_default)
            .limit(1)
        )
        if has_default is None:
            promoted = await self._session.execute(
                update(AiChatModelModel)
                .where(
                    AiChatModelModel.workspace_id == team.value,
                    AiChatModelModel.provider_id.is_(None),
                )
                .values(is_default=True)
                .returning(AiChatModelModel.id)
            )
            if promoted.first() is None:
                await SqlAlchemyChatModelRepository(self._session).add(
                    platform_entry(team, at, is_default=True)
                )
        return len(chat_models.all()), len(assignments.all())

    async def record_test(
        self, provider_id: uuid.UUID, status: ProviderStatus | None, error: str | None, at: datetime
    ) -> None:
        values: dict[str, Any] = {"last_tested_at": at}
        if status is not None:
            values["status"] = status.value
        if error is None:
            values.update(last_error=None, last_error_at=None)
        else:
            values.update(last_error=error, last_error_at=at)
        await self._session.execute(
            update(AiProviderModel).where(AiProviderModel.id == provider_id).values(**values)
        )

    async def record_failure(
        self, provider_id: uuid.UUID, failure: ProviderFailure, at: datetime
    ) -> None:
        values: dict[str, Any] = {"last_error": failure.value, "last_error_at": at}
        status = STATUS_AFTER.get(failure)
        if status is not None:
            values["status"] = status.value
        await self._session.execute(
            update(AiProviderModel).where(AiProviderModel.id == provider_id).values(**values)
        )

    async def record_success(self, provider_id: uuid.UUID, at: datetime) -> None:
        await self._session.execute(
            update(AiProviderModel)
            .where(AiProviderModel.id == provider_id)
            .values(
                last_used_at=at,
                status=func.coalesce(
                    func.nullif(AiProviderModel.status, ProviderStatus.DOWN.value),
                    ProviderStatus.OK.value,
                ),
            )
        )
