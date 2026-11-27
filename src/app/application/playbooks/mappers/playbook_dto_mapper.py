"""Assembling the read model.

Payloads are returned exactly as stored - post-canonicalisation, defaults materialised,
strings NFC-normalised - because that is what was hashed. A client that sent
{"module":"package","name":"nginx"} gets back a payload carrying "state":"present"; the
response is what the platform committed to, not a transcript of the request.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.application.playbooks.dto.playbook_dto import (
    PlaybookDetailDTO,
    PlaybookSummaryDTO,
    StepDTO,
    VersionDTO,
    VersionSummaryDTO,
)
from src.app.domain.compiler.variables import required_variables

if TYPE_CHECKING:
    from collections.abc import Mapping

    from src.app.application.playbooks.dto.playbook_dto import PlaybookInsightDTO, PullsDTO
    from src.app.domain.playbooks.entities.playbook import Playbook
    from src.app.domain.playbooks.entities.playbook_version import PlaybookVersion
    from src.app.domain.playbooks.projections import PlaybookListing, VersionListing
    from src.app.domain.steps.services.canonical_json import JsonValue
    from src.app.domain.steps.value_objects.step_hash import StepHash

# Only the stored document, not the Step entity: the create path assembles its response from
# payloads it has just canonicalised and has no entity to hand, and the read path has the
# entity but needs nothing else off it.
type Payloads = Mapping[StepHash, Mapping[str, JsonValue]]


def variables_of(version: PlaybookVersion, payloads: Payloads) -> tuple[str, ...]:
    """Computed on read rather than stored: it is derived from the frozen steps, so it cannot
    drift, and the heuristic behind it can improve without a backfill."""
    envs = [version.context.env or {}, *(step.context.env or {} for step in version.steps)]
    documents = [payloads[step.step_hash] for step in version.steps]
    scripts = [str(doc["script"]) for doc in documents if doc.get("module") == "raw_shell"]
    templates = [str(doc["content"]) for doc in documents if doc.get("module") == "template"]
    return tuple(required_variables(envs, scripts, templates))


def version_to_dto(
    version: PlaybookVersion, payloads: Payloads, *, pullable: bool, pulls: PullsDTO
) -> VersionDTO:
    return VersionDTO(
        id=version.id.value,
        short_id=version.short_id.value,
        playbook_id=version.playbook_id.value,
        version_number=version.version_number,
        targets=tuple(target.value for target in version.targets.values),
        context=version.context.to_json(),
        revoked_at=version.revoked_at,
        restored_from_version_id=None
        if version.restored_from is None
        else version.restored_from.value,
        created_at=version.created_at,
        pullable=pullable,
        pulls=pulls,
        required_variables=variables_of(version, payloads),
        steps=tuple(
            StepDTO(
                index=step.index,
                # Shown alongside the step, which is not the same as a lookup by hash: it
                # gives the client a stable list key and a way to see two steps are literally
                # the same stored action. No endpoint resolves a hash back to a step.
                hash_id=step.step_hash.value,
                payload=dict(payloads[step.step_hash]),
                context=step.context.to_json(),
            )
            for step in version.steps
        ),
    )


def version_summary(
    version: PlaybookVersion, *, pullable: bool, pulls: PullsDTO
) -> VersionSummaryDTO:
    return VersionSummaryDTO(
        id=version.id.value,
        short_id=version.short_id.value,
        version_number=version.version_number,
        targets=tuple(target.value for target in version.targets.values),
        step_count=len(version.steps),
        revoked_at=version.revoked_at,
        restored_from_version_id=None
        if version.restored_from is None
        else version.restored_from.value,
        created_at=version.created_at,
        pullable=pullable,
        pulls=pulls,
    )


def listing_to_summary(listing: VersionListing, *, pulls: PullsDTO) -> VersionSummaryDTO:
    return VersionSummaryDTO(
        id=listing.id,
        short_id=listing.short_id,
        version_number=listing.version_number,
        targets=listing.targets,
        step_count=listing.step_count,
        revoked_at=listing.revoked_at,
        restored_from_version_id=listing.restored_from_version_id,
        created_at=listing.created_at,
        pullable=listing.pullable,
        pulls=pulls,
    )


def playbook_listing_to_summary(
    listing: PlaybookListing, *, insight: PlaybookInsightDTO, current_pulls: PullsDTO
) -> PlaybookSummaryDTO:
    return PlaybookSummaryDTO(
        id=listing.id,
        short_id=listing.short_id,
        workspace_id=listing.workspace_id,
        title=listing.title,
        default_targets=listing.default_targets,
        visibility=listing.visibility,
        latest_link_enabled=listing.latest_link_enabled,
        tags=insight.tags,
        pulls=insight.pulls,
        current_version=listing_to_summary(listing.current_version, pulls=current_pulls),
        created_at=listing.created_at,
        updated_at=listing.updated_at,
    )


def playbook_summary(
    playbook: Playbook,
    version: PlaybookVersion,
    *,
    pullable: bool,
    insight: PlaybookInsightDTO,
    current_pulls: PullsDTO,
) -> PlaybookSummaryDTO:
    return PlaybookSummaryDTO(
        id=playbook.id.value,
        short_id=playbook.short_id.value,
        workspace_id=playbook.workspace_id.value,
        title=playbook.title.value,
        default_targets=tuple(target.value for target in playbook.targets.values),
        visibility=playbook.visibility.value,
        latest_link_enabled=playbook.latest_link_enabled,
        tags=insight.tags,
        pulls=insight.pulls,
        current_version=version_summary(version, pullable=pullable, pulls=current_pulls),
        created_at=playbook.created_at,
        updated_at=playbook.updated_at,
    )


def playbook_detail(
    playbook: Playbook,
    version: PlaybookVersion,
    payloads: Payloads,
    *,
    pullable: bool,
    insight: PlaybookInsightDTO,
    current_pulls: PullsDTO,
) -> PlaybookDetailDTO:
    return PlaybookDetailDTO(
        summary=playbook_summary(
            playbook, version, pullable=pullable, insight=insight, current_pulls=current_pulls
        ),
        default_context=playbook.context.to_json(),
        current_version=version_to_dto(version, payloads, pullable=pullable, pulls=current_pulls),
        forked_from_version_id=None if playbook.forked_from is None else playbook.forked_from.value,
    )
