from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.domain.playbooks.entities.playbook import Playbook
from src.app.domain.playbooks.entities.playbook_version import PlaybookVersion
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
from src.app.domain.playbooks.value_objects.os_target import OsTarget, Targets, Visibility
from src.app.domain.playbooks.value_objects.playbook_title import PlaybookTitle
from src.app.domain.playbooks.value_objects.short_id import ShortId
from src.app.domain.playbooks.value_objects.version_step import VersionStep
from src.app.domain.steps.payloads.context import StepContext
from src.app.domain.steps.value_objects.step_hash import StepHash
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.infrastructure.persistence.sqlalchemy.models.playbook_model import (
    PlaybookModel,
    PlaybookVersionModel,
    PlaybookVersionStepModel,
)

if TYPE_CHECKING:
    from collections.abc import Sequence


def playbook_to_domain(model: PlaybookModel) -> Playbook:
    return Playbook(
        id=PlaybookId(model.id),
        short_id=ShortId(model.short_id),
        workspace_id=WorkspaceId(model.workspace_id),
        user_id=UserId(model.user_id),
        title=PlaybookTitle(model.title),
        targets=Targets.of(OsTarget(target) for target in model.targets),
        visibility=Visibility(model.visibility),
        latest_link_enabled=model.latest_link_enabled,
        context=StepContext.from_json(model.context),
        current_version_id=VersionId(model.current_version_id),
        created_at=model.created_at,
        updated_at=model.updated_at,
        deleted_at=model.deleted_at,
        forked_from=(
            None
            if model.forked_from_version_id is None
            else VersionId(model.forked_from_version_id)
        ),
    )


def playbook_to_model(playbook: Playbook) -> PlaybookModel:
    return PlaybookModel(
        id=playbook.id.value,
        short_id=playbook.short_id.value,
        workspace_id=playbook.workspace_id.value,
        user_id=playbook.user_id.value,
        title=playbook.title.value,
        os_target=None if playbook.os_target is None else playbook.os_target.value,
        targets=[target.value for target in playbook.targets.values],
        visibility=playbook.visibility.value,
        latest_link_enabled=playbook.latest_link_enabled,
        context=playbook.context.to_json(),
        current_version_id=playbook.current_version_id.value,
        created_at=playbook.created_at,
        updated_at=playbook.updated_at,
        deleted_at=playbook.deleted_at,
        forked_from_version_id=None if playbook.forked_from is None else playbook.forked_from.value,
    )


def version_to_domain(
    model: PlaybookVersionModel, steps: Sequence[PlaybookVersionStepModel]
) -> PlaybookVersion:
    return PlaybookVersion(
        id=VersionId(model.id),
        short_id=ShortId(model.short_id),
        playbook_id=PlaybookId(model.playbook_id),
        version_number=model.version_number,
        targets=Targets.of(OsTarget(target) for target in model.targets),
        context=StepContext.from_json(model.context),
        steps=tuple(
            VersionStep(
                index=step.step_index,
                step_hash=StepHash(step.step_id),
                context=StepContext.from_json(step.context),
            )
            for step in sorted(steps, key=lambda step: step.step_index)
        ),
        created_at=model.created_at,
        revoked_at=model.revoked_at,
        restored_from=(
            None
            if model.restored_from_version_id is None
            else VersionId(model.restored_from_version_id)
        ),
    )


def version_to_model(version: PlaybookVersion) -> PlaybookVersionModel:
    return PlaybookVersionModel(
        id=version.id.value,
        short_id=version.short_id.value,
        playbook_id=version.playbook_id.value,
        version_number=version.version_number,
        os_target=None if version.os_target is None else version.os_target.value,
        targets=[target.value for target in version.targets.values],
        context=version.context.to_json(),
        created_at=version.created_at,
        revoked_at=version.revoked_at,
        restored_from_version_id=None
        if version.restored_from is None
        else version.restored_from.value,
    )


def version_steps_to_models(version: PlaybookVersion) -> list[PlaybookVersionStepModel]:
    return [
        PlaybookVersionStepModel(
            version_id=version.id.value,
            step_index=step.index,
            step_id=step.step_hash.value,
            context=step.context.to_json(),
        )
        for step in version.steps
    ]
