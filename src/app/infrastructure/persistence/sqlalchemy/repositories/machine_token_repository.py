from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from sqlalchemy import delete, func, or_, select, update

from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.machine_tokens import (
    MachineToken,
    MachineTokenListing,
    MachineTokenRepository,
    ScopedPlaybook,
)
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.infrastructure.persistence.sqlalchemy.models.machine_model import (
    MachineTokenModel,
    MachineTokenPlaybookModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.playbook_model import PlaybookModel
from src.app.infrastructure.persistence.sqlalchemy.models.user_model import UserModel

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession


def _entity(model: MachineTokenModel, playbook_ids: Iterable[PlaybookId] = ()) -> MachineToken:
    return MachineToken(
        id=model.id,
        workspace_id=WorkspaceId(model.workspace_id),
        name=model.name,
        prefix=model.prefix,
        token_hash=model.token_hash,
        all_playbooks=model.all_playbooks,
        playbook_ids=frozenset(playbook_ids),
        created_by=None if model.created_by is None else UserId(model.created_by),
        created_at=model.created_at,
        expires_at=model.expires_at,
        last_used_at=model.last_used_at,
        revoked_at=model.revoked_at,
    )


class SqlAlchemyMachineTokenRepository(MachineTokenRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, token: MachineToken) -> MachineToken:
        model = MachineTokenModel(
            workspace_id=token.workspace_id.value,
            name=token.name,
            prefix=token.prefix,
            token_hash=token.token_hash,
            all_playbooks=token.all_playbooks,
            created_by=None if token.created_by is None else token.created_by.value,
            expires_at=token.expires_at,
        )
        self._session.add(model)
        await self._session.flush()
        self._session.add_all(
            MachineTokenPlaybookModel(token_id=model.id, playbook_id=playbook_id.value)
            for playbook_id in token.playbook_ids
        )
        await self._session.flush()
        await self._session.refresh(model)
        return _entity(model, token.playbook_ids)

    async def list_for(self, workspace_id: WorkspaceId) -> list[MachineTokenListing]:
        rows = (
            await self._session.execute(
                select(MachineTokenModel, UserModel.username)
                .outerjoin(UserModel, UserModel.id == MachineTokenModel.created_by)
                .where(MachineTokenModel.workspace_id == workspace_id.value)
                .order_by(MachineTokenModel.created_at.desc(), MachineTokenModel.id.desc())
            )
        ).all()
        scoped: dict[int, list[ScopedPlaybook]] = defaultdict(list)
        if rows:
            chosen = await self._session.execute(
                select(MachineTokenPlaybookModel.token_id, PlaybookModel.id, PlaybookModel.title)
                .join(PlaybookModel, PlaybookModel.id == MachineTokenPlaybookModel.playbook_id)
                .where(MachineTokenPlaybookModel.token_id.in_([model.id for model, _ in rows]))
                .order_by(PlaybookModel.title)
            )
            for token_id, playbook_id, title in chosen.tuples():
                scoped[token_id].append(ScopedPlaybook(PlaybookId(playbook_id), title))
        return [
            MachineTokenListing(
                token=_entity(model, (found.id for found in scoped[model.id])),
                playbooks=scoped[model.id],
                created_by=username,
            )
            for model, username in rows
        ]

    async def count_active(self, workspace_id: WorkspaceId, now: datetime) -> int:
        counted = await self._session.scalar(
            select(func.count())
            .select_from(MachineTokenModel)
            .where(
                MachineTokenModel.workspace_id == workspace_id.value,
                MachineTokenModel.revoked_at.is_(None),
                or_(MachineTokenModel.expires_at.is_(None), MachineTokenModel.expires_at > now),
            )
        )
        return int(counted or 0)

    async def revoke(self, workspace_id: WorkspaceId, token_id: int, at: datetime) -> bool:
        revoked = await self._session.execute(
            update(MachineTokenModel)
            .where(
                MachineTokenModel.id == token_id,
                MachineTokenModel.workspace_id == workspace_id.value,
                MachineTokenModel.revoked_at.is_(None),
            )
            .values(revoked_at=at)
            .returning(MachineTokenModel.id)
        )
        return revoked.scalar_one_or_none() is not None

    async def find(self, token_hash: str) -> MachineToken | None:
        model = await self._session.scalar(
            select(MachineTokenModel).where(MachineTokenModel.token_hash == token_hash)
        )
        return await self._with_scope(model)

    async def get(self, token_id: int) -> MachineToken | None:
        return await self._with_scope(await self._session.get(MachineTokenModel, token_id))

    async def _with_scope(self, model: MachineTokenModel | None) -> MachineToken | None:
        if model is None:
            return None
        chosen = await self._session.scalars(
            select(MachineTokenPlaybookModel.playbook_id).where(
                MachineTokenPlaybookModel.token_id == model.id
            )
        )
        return _entity(model, (PlaybookId(playbook_id) for playbook_id in chosen))

    async def unscope(self, playbook_id: PlaybookId) -> None:
        await self._session.execute(
            delete(MachineTokenPlaybookModel).where(
                MachineTokenPlaybookModel.playbook_id == playbook_id.value
            )
        )
