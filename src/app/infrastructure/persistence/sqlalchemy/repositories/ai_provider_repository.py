from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError

from src.app.application.ai.providers import ProviderInUseError
from src.app.domain.ai.assignments import Purpose
from src.app.domain.ai.providers import (
    STATUS_AFTER,
    Provider,
    ProviderKind,
    ProviderListing,
    ProviderRepository,
    ProviderStatus,
)
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.infrastructure.persistence.sqlalchemy.models.ai_model import (
    AiAssignmentModel,
    AiProviderModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.user_model import UserModel

if TYPE_CHECKING:
    import uuid
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.domain.ai.providers import ProviderChange, ProviderFailure


def _provider(model: AiProviderModel) -> Provider:
    return Provider(
        id=model.id,
        workspace_id=WorkspaceId(model.workspace_id),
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


class SqlAlchemyProviderRepository(ProviderRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def listing(self, workspace_id: WorkspaceId) -> list[ProviderListing]:
        rows = await self._session.execute(
            select(AiProviderModel, UserModel.username)
            .outerjoin(UserModel, UserModel.id == AiProviderModel.created_by)
            .where(AiProviderModel.workspace_id == workspace_id.value)
            .order_by(AiProviderModel.created_at, AiProviderModel.id)
        )
        return [ProviderListing(_provider(model), username) for model, username in rows.tuples()]

    async def get(self, workspace_id: WorkspaceId, provider_id: uuid.UUID) -> Provider | None:
        model = await self._session.scalar(
            select(AiProviderModel).where(
                AiProviderModel.id == provider_id,
                AiProviderModel.workspace_id == workspace_id.value,
            )
        )
        return None if model is None else _provider(model)

    async def count(self, workspace_id: WorkspaceId) -> int:
        counted = await self._session.scalar(
            select(func.count())
            .select_from(AiProviderModel)
            .where(AiProviderModel.workspace_id == workspace_id.value)
        )
        return int(counted or 0)

    async def name_taken(
        self, workspace_id: WorkspaceId, name: str, *, other_than: uuid.UUID | None = None
    ) -> bool:
        query = select(AiProviderModel.id).where(
            AiProviderModel.workspace_id == workspace_id.value, AiProviderModel.name == name
        )
        if other_than is not None:
            query = query.where(AiProviderModel.id != other_than)
        return await self._session.scalar(query.limit(1)) is not None

    async def add(self, provider: Provider) -> None:
        self._session.add(
            AiProviderModel(
                id=provider.id,
                workspace_id=provider.workspace_id.value,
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
        workspace_id: WorkspaceId,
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
            .where(
                AiProviderModel.id == provider_id,
                AiProviderModel.workspace_id == workspace_id.value,
            )
            .values(**values)
            .returning(AiProviderModel)
            .execution_options(synchronize_session=False)
        )
        return None if model is None else _provider(model)

    async def remove(self, workspace_id: WorkspaceId, provider_id: uuid.UUID) -> Provider | None:
        try:
            async with self._session.begin_nested():
                await self._session.execute(
                    delete(AiAssignmentModel).where(
                        AiAssignmentModel.provider_id == provider_id,
                        AiAssignmentModel.workspace_id == workspace_id.value,
                        AiAssignmentModel.purpose == Purpose.AGENT.value,
                    )
                )
                model = await self._session.scalar(
                    delete(AiProviderModel)
                    .where(
                        AiProviderModel.id == provider_id,
                        AiProviderModel.workspace_id == workspace_id.value,
                    )
                    .returning(AiProviderModel)
                )
        except IntegrityError as exc:
            raise ProviderInUseError from exc
        return None if model is None else _provider(model)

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
