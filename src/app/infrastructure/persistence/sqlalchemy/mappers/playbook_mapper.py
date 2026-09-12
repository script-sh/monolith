from __future__ import annotations

from typing import TYPE_CHECKING, Any

from src.app.domain.playbooks.entities.playbook import Playbook
from src.app.domain.playbooks.entities.playbook_version import PlaybookVersion
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
from src.app.domain.playbooks.value_objects.os_target import OsTarget, Visibility
from src.app.domain.playbooks.value_objects.playbook_title import PlaybookTitle
from src.app.domain.playbooks.value_objects.version_step import VersionStep
from src.app.domain.steps.payloads.context import StepContext
from src.app.domain.steps.value_objects.step_hash import StepHash
from src.app.domain.users.value_objects.user_id import UserId
from src.app.infrastructure.persistence.sqlalchemy.models.playbook_model import (
    PlaybookModel,
    PlaybookVersionModel,
    PlaybookVersionStepModel,
)

if TYPE_CHECKING:
    from collections.abc import Sequence


def context_to_json(context: StepContext) -> dict[str, Any]:
    """`None` fields are dropped rather than stored as nulls, so that a context has one
    spelling in the column - the unchanged-version comparison canonicalises what it reads
    back, and two spellings of the same absence would make an unchanged save look changed."""
    return context.model_dump(mode="json", exclude_none=True)


def context_from_json(raw: dict[str, Any] | None) -> StepContext:
    return StepContext.model_validate(raw or {})


def playbook_to_domain(model: PlaybookModel) -> Playbook:
    return Playbook(
        id=PlaybookId(model.id),
        user_id=UserId(model.user_id),
        title=PlaybookTitle(model.title),
        os_target=OsTarget(model.os_target),
        visibility=Visibility(model.visibility),
        context=context_from_json(model.context),
        current_version_id=VersionId(model.current_version_id),
        created_at=model.created_at,
        updated_at=model.updated_at,
        deleted_at=model.deleted_at,
    )


def playbook_to_model(playbook: Playbook) -> PlaybookModel:
    return PlaybookModel(
        id=playbook.id.value,
        user_id=playbook.user_id.value,
        title=playbook.title.value,
        os_target=playbook.os_target.value,
        visibility=playbook.visibility.value,
        context=context_to_json(playbook.context),
        current_version_id=playbook.current_version_id.value,
        created_at=playbook.created_at,
        updated_at=playbook.updated_at,
        deleted_at=playbook.deleted_at,
    )


def version_to_domain(
    model: PlaybookVersionModel, steps: Sequence[PlaybookVersionStepModel]
) -> PlaybookVersion:
    return PlaybookVersion(
        id=VersionId(model.id),
        playbook_id=PlaybookId(model.playbook_id),
        version_number=model.version_number,
        os_target=OsTarget(model.os_target),
        context=context_from_json(model.context),
        steps=tuple(
            VersionStep(
                index=step.step_index,
                step_hash=StepHash(step.step_id),
                context=context_from_json(step.context),
            )
            for step in sorted(steps, key=lambda step: step.step_index)
        ),
        created_at=model.created_at,
        revoked_at=model.revoked_at,
    )


def version_to_model(version: PlaybookVersion) -> PlaybookVersionModel:
    return PlaybookVersionModel(
        id=version.id.value,
        playbook_id=version.playbook_id.value,
        version_number=version.version_number,
        os_target=version.os_target.value,
        context=context_to_json(version.context),
        created_at=version.created_at,
        revoked_at=version.revoked_at,
    )


def version_steps_to_models(version: PlaybookVersion) -> list[PlaybookVersionStepModel]:
    return [
        PlaybookVersionStepModel(
            version_id=version.id.value,
            step_index=step.index,
            step_id=step.step_hash.value,
            context=context_to_json(step.context),
        )
        for step in version.steps
    ]
