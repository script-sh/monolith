from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import and_, or_

from src.app.infrastructure.persistence.sqlalchemy.models.ai_model import AiProviderModel

if TYPE_CHECKING:
    from sqlalchemy import ColumnElement

    from src.app.domain.ai.providers import ProviderScope
    from src.app.infrastructure.persistence.sqlalchemy.models.workspace_model import (
        WorkspaceModel,
    )


def resolved_by(workspace: type[WorkspaceModel]) -> ColumnElement[bool]:
    """The provider rows a workspace resolves: its organisation's when it has one, otherwise its
    own. Every provider read and every reference join carries this, so a row outside the scope
    is a miss and never a route to the platform (ORGANIZATIONS_SPEC D13)."""
    return or_(
        and_(
            workspace.organization_id.is_not(None),
            AiProviderModel.organization_id == workspace.organization_id,
        ),
        and_(
            workspace.organization_id.is_(None),
            AiProviderModel.workspace_id == workspace.id,
        ),
    )


def owned_by(scope: ProviderScope) -> ColumnElement[bool]:
    if scope.organization_id is not None:
        return AiProviderModel.organization_id == scope.organization_id.value
    assert scope.workspace_id is not None
    return AiProviderModel.workspace_id == scope.workspace_id.value
