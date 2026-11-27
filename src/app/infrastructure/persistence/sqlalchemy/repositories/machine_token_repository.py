from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from sqlalchemy import and_, case, delete, exists, func, not_, or_, select, update

from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.machine_tokens import (
    ClosedOnboarding,
    MachineToken,
    MachineTokenListing,
    MachineTokenRepository,
    ScopedPlaybook,
    TokenPurpose,
)
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.infrastructure.persistence.sqlalchemy.models.fleet_model import MachineModel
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
        enroll_until=model.enroll_until,
        enrollments_left=model.enrollments_left,
        purpose=TokenPurpose(model.purpose),
        agent_labels=model.agent_labels,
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
            enroll_until=token.enroll_until,
            enrollments_left=token.enrollments_left,
            purpose=token.purpose.value,
            agent_labels=token.agent_labels,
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
                not_(
                    and_(
                        MachineTokenModel.purpose == TokenPurpose.ONBOARDING.value,
                        MachineTokenModel.enroll_until <= now,
                    )
                ),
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

    async def spend_enrolment(self, token_id: int) -> bool:
        """An onboarding token expires with its window until it enrols a machine; the spend that
        enrols one clears the expiry in the same statement, because the machine pulls as the
        token from then on (`FLEET_SPEC.md` E3)."""
        spent = await self._session.execute(
            update(MachineTokenModel)
            .where(
                MachineTokenModel.id == token_id,
                MachineTokenModel.revoked_at.is_(None),
                or_(
                    MachineTokenModel.expires_at.is_(None),
                    MachineTokenModel.expires_at > func.now(),
                ),
                or_(
                    MachineTokenModel.enroll_until.is_(None),
                    MachineTokenModel.enroll_until > func.now(),
                ),
                or_(
                    MachineTokenModel.enrollments_left.is_(None),
                    MachineTokenModel.enrollments_left > 0,
                ),
            )
            .values(
                enrollments_left=MachineTokenModel.enrollments_left - 1,
                expires_at=case(
                    (MachineTokenModel.purpose == TokenPurpose.ONBOARDING.value, None),
                    else_=MachineTokenModel.expires_at,
                ),
            )
            .returning(MachineTokenModel.id)
        )
        return spent.scalar_one_or_none() is not None

    async def close_onboarding(
        self, workspace_id: WorkspaceId, created_by: UserId
    ) -> ClosedOnboarding:
        """Locks the tokens first: an enrolment in flight holds its token's row from its spend to
        its commit, so the statements that follow, each with a fresh snapshot, see the machine it
        enrolled and keep the token live. Times are the database's, as the spend's are."""
        earlier = list(
            await self._session.scalars(
                select(MachineTokenModel.id)
                .where(
                    MachineTokenModel.workspace_id == workspace_id.value,
                    MachineTokenModel.created_by == created_by.value,
                    MachineTokenModel.purpose == TokenPurpose.ONBOARDING.value,
                    MachineTokenModel.revoked_at.is_(None),
                )
                .order_by(MachineTokenModel.id)
                .with_for_update()
            )
        )
        if not earlier:
            return ClosedOnboarding(revoked=[], closed=[])
        live_machine = exists().where(
            MachineModel.token_id == MachineTokenModel.id, MachineModel.revoked_at.is_(None)
        )
        revoked = await self._session.scalars(
            update(MachineTokenModel)
            .where(MachineTokenModel.id.in_(earlier), ~live_machine)
            .values(revoked_at=func.now())
            .returning(MachineTokenModel.id)
            .execution_options(synchronize_session=False)
        )
        revoked_ids = sorted(revoked)
        closed = await self._session.scalars(
            update(MachineTokenModel)
            .where(
                MachineTokenModel.id.in_(earlier),
                MachineTokenModel.revoked_at.is_(None),
                or_(
                    MachineTokenModel.enroll_until.is_(None),
                    MachineTokenModel.enroll_until > func.now(),
                ),
            )
            .values(enroll_until=func.now())
            .returning(MachineTokenModel.id)
            .execution_options(synchronize_session=False)
        )
        return ClosedOnboarding(revoked=revoked_ids, closed=sorted(closed))

    async def unscope(self, playbook_id: PlaybookId) -> None:
        await self._session.execute(
            delete(MachineTokenPlaybookModel).where(
                MachineTokenPlaybookModel.playbook_id == playbook_id.value
            )
        )
